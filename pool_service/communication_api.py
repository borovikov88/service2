import json
from datetime import datetime, timezone as datetime_timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.http import FileResponse, JsonResponse
from django.core.cache import cache
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST

from pool_service.communication_models import (
    ChannelConnection,
    CommunicationChannel,
    Conversation,
    ConversationMessage,
    MessageAttachment,
    PhoneCall,
    TelephonyConnection,
    TelephonyEmployeeIdentity,
    WebsiteRequest,
)
from pool_service.communication_recordings import download_call_recording
from pool_service.communication_services import receive_message
from pool_service.services.employee_identity_sync import resolve_call_employee
from pool_service.models import Client, OrganizationAccess
from pool_service.communication_avito import AvitoError, ingest_webhook
from pool_service.client_phone_matching import clients_by_phone
from pool_service.phone_utils import canonical_phone_value


MAX_BODY_BYTES = 64 * 1024


def _error(message, status=400):
    return JsonResponse({"error": message}, status=status)


@sensitive_variables("authorization", "token")
def _connection(request, public_id, kind=CommunicationChannel.KIND_WEBSITE):
    authorization = request.headers.get("Authorization", "")
    token = authorization[7:] if authorization.startswith("Bearer ") else ""
    return _authenticated_message_connection(request, public_id, kind, token)


@sensitive_variables("token")
def _authenticated_message_connection(request, public_id, kind, token):
    remote_address = request.META.get("REMOTE_ADDR", "unknown")
    throttle_key = f"{kind}-communications:{public_id}:{remote_address}"
    if cache.add(throttle_key, 1, timeout=60):
        request_count = 1
    else:
        try:
            request_count = cache.incr(throttle_key)
        except ValueError:
            cache.set(throttle_key, 1, timeout=60)
            request_count = 1
    if request_count > 300:
        return None
    connection = get_object_or_404(
        ChannelConnection.objects.select_related("channel__organization"),
        public_id=public_id,
        is_active=True,
        channel__is_active=True,
        channel__kind=kind,
    )
    if not connection.check_api_token(token):
        return None
    return connection


def _avito_connection(request, public_id, webhook_token):
    remote_address = request.META.get("REMOTE_ADDR", "unknown")
    throttle_key = f"avito-webhook:{public_id}:{remote_address}"
    if cache.get(throttle_key, 0) >= 300:
        return None
    try:
        cache.incr(throttle_key)
    except ValueError:
        cache.set(throttle_key, 1, timeout=60)
    connection = get_object_or_404(
        ChannelConnection.objects.select_related("channel__organization"),
        public_id=public_id,
        is_active=True,
        channel__is_active=True,
        channel__kind="avito",
    )
    return connection if connection.check_api_token(webhook_token) else None


def _mark_avito_webhook_event(connection, result, *, error="", message_present=False, message=None):
    authenticated = (connection.channel_id, connection.channel.organization_id,
        str(connection.external_id), connection.api_token_hash,
        connection.is_active, connection.channel.is_active)
    with transaction.atomic():
        locked = ChannelConnection.objects.select_for_update().select_related("channel").get(pk=connection.pk)
        current = (locked.channel_id, locked.channel.organization_id, str(locked.external_id),
                   locked.api_token_hash, locked.is_active, locked.channel.is_active)
        if current != authenticated or not locked.is_active or not locked.channel.is_active:
            return
        settings_data = dict(locked.settings or {})
        settings_data["avito_webhook_last_received_at"] = timezone.now().isoformat()
        settings_data["avito_webhook_last_result"] = result
        from .avito_services_workplace_setup import stamp_incoming
        stamp_incoming(locked, settings_data, result, expected_hash=connection.api_token_hash,
                       message_present=message_present, message=message)
        if error:
            settings_data["avito_webhook_last_error"] = error[:120]
        else:
            settings_data.pop("avito_webhook_last_error", None)
        locked.settings = settings_data
        locked.save(update_fields=["settings"])
        connection.settings = settings_data


def _payload(request):
    if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY_BYTES:
        raise ValueError("payload_too_large")
    raw_body = request.body
    if len(raw_body) > MAX_BODY_BYTES:
        raise ValueError("payload_too_large")
    try:
        data = json.loads(raw_body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("invalid_json")
    if not isinstance(data, dict):
        raise ValueError("invalid_json")
    return data


def _text(data, name, limit, required=False):
    value = data.get(name, "")
    if not isinstance(value, str):
        raise ValueError(f"invalid_{name}")
    value = value.strip()
    if required and not value:
        raise ValueError(f"missing_{name}")
    return value[:limit]


def _identifier(data, name, limit):
    value = data.get(name, "")
    if not isinstance(value, str):
        raise ValueError(f"invalid_{name}")
    value = value.strip()
    if not value:
        raise ValueError(f"missing_{name}")
    if len(value) > limit:
        raise ValueError(f"invalid_{name}")
    return value


@csrf_exempt
@require_POST
def website_chat_message(request, public_id):
    connection = _connection(request, public_id)
    if not connection:
        return _error("unauthorized", 401)
    try:
        data = _payload(request)
        session_id = _identifier(data, "session_id", 250)
        message_id = _identifier(data, "message_id", 255)
        name = _text(data, "name", 255, required=True)
        phone = _text(data, "phone", 40)
        body = _text(data, "body", 10000, required=True)
    except ValueError as exc:
        return _error(str(exc))
    message, created = receive_message(
        connection=connection,
        external_conversation_id=f"chat:{session_id}",
        participant_name=name,
        participant_phone=phone,
        body=body,
        external_message_id=message_id,
    )
    return JsonResponse({"message_id": message.pk, "conversation_id": str(message.conversation.uuid), "created": created}, status=201 if created else 200)


@csrf_exempt
@require_POST
@transaction.atomic
def website_request_create(request, public_id):
    connection = _connection(request, public_id)
    if not connection:
        return _error("unauthorized", 401)
    try:
        data = _payload(request)
        request_id = _identifier(data, "request_id", 247)
        name = _text(data, "name", 255, required=True)
        phone = _text(data, "phone", 40, required=True)
        service = _text(data, "service", 255)
        delivery = _text(data, "delivery", 255)
        address = _text(data, "address", 500)
        comment = _text(data, "comment", 10000)
    except ValueError as exc:
        return _error(str(exc))
    message, created = receive_message(
        connection=connection,
        external_conversation_id=f"request:{request_id}",
        participant_name=name,
        participant_phone=phone,
        body=comment or f"Заявка: {service}",
        external_message_id=f"request:{request_id}",
    )
    website_request, _ = WebsiteRequest.objects.get_or_create(
        conversation=message.conversation,
        defaults={"service": service, "delivery": delivery, "address": address, "comment": comment, "submitted_at": timezone.now()},
    )
    return JsonResponse({"request_id": website_request.pk, "conversation_id": str(message.conversation.uuid), "created": created}, status=201 if created else 200)


@csrf_exempt
@require_POST
@transaction.atomic
def site_callback_create(request, public_id):
    from uuid import UUID
    import re
    from pool_service.phone_utils import normalize_phone
    from pool_service.crm_commercial_models import CrmIntakeActivation

    connection = _connection(request, public_id, CommunicationChannel.KIND_SITE_CALLBACK)
    if not connection:
        return _error("unauthorized", 401)
    org = connection.channel.organization
    if not (org.crm_v2_read and org.crm_v2_write and org.crm_intake_process
            and CrmIntakeActivation.objects.filter(organization=org, starts_at__lte=timezone.now()).exists()):
        return _error("intake_unavailable", 503)
    try:
        data = _payload(request)
        event_id = UUID(_identifier(data, "request_id", 36))
        name = _text(data, "name", 255, required=True)
        phone = _text(data, "phone", 40, required=True)
        service = _text(data, "service", 255, required=True)
        email = _text(data, "email", 254)
        page = _text(data, "page", 500, required=True)
        comment = _text(data, "comment", 2000)
        if not re.fullmatch(r"[+0-9 ().-]+", phone) or not normalize_phone(phone):
            raise ValueError("invalid_phone")
        if "\r" in email or "\n" in email:
            raise ValueError("invalid_email")
        if not page.startswith("/") or page.startswith("//") or any(c in page for c in ("?", "#", "\\", "\n", "\r")):
            raise ValueError("invalid_page")
    except ValueError:
        return _error("invalid_callback")
    phone = canonical_phone_value(phone)
    body = "\n".join(x for x in (
        f"Заявка с основного сайта · {service}", f"Страница: {page}", f"Имя: {name}",
        f"Телефон: {phone}", f"Email: {email}" if email else "", comment,
    ) if x)
    key = f"callback:{event_id}"
    message, created = receive_message(connection=connection, external_conversation_id=key,
        participant_name=name, participant_phone=phone, body=body, external_message_id=key)
    if message.body != body:
        return _error("request_id_conflict", 409)
    WebsiteRequest.objects.get_or_create(conversation=message.conversation,
        defaults={"service": service, "comment": comment, "submitted_at": message.created_at})
    return JsonResponse({"accepted": True, "request_id": str(event_id)}, status=201 if created else 200)


def pending_website_replies(conversation, after=0):
    message_ids = list(
        conversation.messages.filter(
            direction=ConversationMessage.DIRECTION_OUT,
            delivery_status__in=(
                ConversationMessage.DELIVERY_PENDING,
                ConversationMessage.DELIVERY_SENDING,
            ),
            pk__gt=after,
        ).order_by("pk").values_list("pk", flat=True)[:100]
    )
    ConversationMessage.objects.filter(
        pk__in=message_ids,
        delivery_status=ConversationMessage.DELIVERY_PENDING,
    ).update(delivery_status=ConversationMessage.DELIVERY_SENDING, delivery_error="")
    messages = conversation.messages.filter(
        pk__in=message_ids,
        delivery_status=ConversationMessage.DELIVERY_SENDING,
    ).order_by("pk")
    return messages.prefetch_related("attachments")


@csrf_exempt
@require_http_methods(["GET"])
def website_outbox(request, public_id, session_id):
    connection = _connection(request, public_id)
    if not connection:
        return _error("unauthorized", 401)
    if len(session_id) > 250:
        return _error("invalid_session_id")
    conversation = get_object_or_404(Conversation, organization_id=connection.channel.organization_id, connection=connection, external_id=f"chat:{session_id}")
    try:
        after = max(0, int(request.GET.get("after", "0")))
    except ValueError:
        return _error("invalid_after")
    result = []
    for item in pending_website_replies(conversation, after):
        attachments = [{
            "id": attachment.pk,
            "name": attachment.original_name,
            "content_type": attachment.content_type,
            "size": attachment.original_size,
            "url": request.build_absolute_uri(reverse("website_chat_attachment", args=[public_id, session_id, attachment.pk])),
        } for attachment in item.attachments.all()]
        result.append({"id": item.pk, "body": item.body, "created_at": item.created_at.isoformat(), "attachments": attachments})
    return JsonResponse({"messages": result})


@csrf_exempt
@require_POST
def website_outbox_ack(request, public_id, session_id):
    connection = _connection(request, public_id)
    if not connection:
        return _error("unauthorized", 401)
    try:
        data = _payload(request)
        message_ids = data.get("message_ids", [])
        if len(session_id) > 250:
            raise ValueError("invalid_session_id")
        if not isinstance(message_ids, list) or len(message_ids) > 100 or not all(type(item) is int and item > 0 for item in message_ids):
            raise ValueError("invalid_message_ids")
    except ValueError as exc:
        return _error(str(exc))
    scoped = ConversationMessage.objects.filter(conversation__connection=connection,
        conversation__organization_id=connection.channel.organization_id,
        conversation__external_id=f"chat:{session_id}")
    return JsonResponse({"acknowledged": ack_website_replies(scoped, message_ids)})


def ack_website_replies(messages, ids):
    return messages.filter(direction="out", delivery_status=ConversationMessage.DELIVERY_SENDING, pk__in=ids).update(
        delivery_status=ConversationMessage.DELIVERY_DELIVERED, delivered_at=timezone.now(), delivery_error="")


@csrf_exempt
@require_http_methods(["GET"])
def website_chat_attachment(request, public_id, session_id, attachment_id):
    connection = _connection(request, public_id)
    if not connection:
        return _error("unauthorized", 401)
    scoped = ConversationMessage.objects.filter(conversation__connection=connection,
        conversation__organization_id=connection.channel.organization_id,
        conversation__external_id=f"chat:{session_id}")
    return website_attachment_response(scoped, attachment_id)


def website_attachment_response(messages, attachment_id):
    attachment = get_object_or_404(MessageAttachment, pk=attachment_id, message__in=messages.filter(direction="out"))
    response = FileResponse(
        attachment.original.open("rb"),
        as_attachment=True,
        filename=attachment.original_name,
        content_type="application/octet-stream",
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


@csrf_exempt
@require_POST
@sensitive_variables("secret", "parsed")
def max_webhook(request, public_id):
    from pool_service.communication_max import ingest_update, parse_message

    secret = request.headers.get("X-Max-Bot-Api-Secret", "")
    if not 5 <= len(secret) <= 256:
        return _error("forbidden", 403)
    connection = _authenticated_message_connection(request, public_id, CommunicationChannel.KIND_MAX, secret)
    if not connection:
        return _error("forbidden", 403)

    try:
        parsed = parse_message(_payload(request), connection.external_id)
    except ValueError:
        return _error("invalid_max_update")
    if parsed is not None:
        try:
            ingest_update(connection, parsed)
        except ValueError:
            return _error("max_connection_or_dialog_changed", 409)
    return JsonResponse({"ok": True})


@csrf_exempt
@require_POST
def avito_webhook(request, public_id, webhook_token):
    connection = _avito_connection(request, public_id, webhook_token)
    if not connection:
        return _error("unauthorized", 401)
    try:
        payload = _payload(request)
        message, created = ingest_webhook(connection, payload)
    except (ValueError, AvitoError) as exc:
        # Avito requires the registered webhook endpoint to answer HTTP 200.
        # Provider-contract errors are therefore acknowledged while a sanitized
        # diagnostic marker is retained for the owner.
        _mark_avito_webhook_event(connection, "error", error=str(exc))
        return JsonResponse({"accepted": True, "created": False, "error": str(exc)})
    result = "created" if created else ("duplicate" if message else "ignored")
    _mark_avito_webhook_event(connection, result, message_present=message is not None, message=message)
    return JsonResponse({
        "accepted": True,
        "created": created,
        "message_id": message.pk if message else None,
    })


def _megafon_payload(request):
    content_type = (request.content_type or "").lower()
    if content_type.startswith("application/json"):
        return _payload(request)
    if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY_BYTES:
        raise ValueError("payload_too_large")
    data = request.POST.dict()
    if not data:
        raise ValueError("invalid_payload")
    return data


def _megafon_connection(request, public_id, data):
    remote_address = request.META.get("REMOTE_ADDR", "unknown")
    throttle_key = f"megafon-webhook:{public_id}:{remote_address}"
    if cache.add(throttle_key, 1, timeout=60):
        request_count = 1
    else:
        try:
            request_count = cache.incr(throttle_key)
        except ValueError:
            cache.set(throttle_key, 1, timeout=60)
            request_count = 1
    if request_count > 600:
        return None, None

    connection = get_object_or_404(
        ChannelConnection.objects.select_related("channel__organization"),
        public_id=public_id,
        is_active=True,
        channel__is_active=True,
        channel__kind="megafon",
    )
    crm_token = str(data.get("crm_token", "") or "").strip()
    if not connection.check_api_token(crm_token):
        return None, None
    telephony = get_object_or_404(
        TelephonyConnection,
        organization=connection.channel.organization,
        external_id=connection.external_id,
        is_active=True,
    )
    return connection, telephony


def _megafon_contacts(organization, phone):
    return clients_by_phone(organization, phone)


def _megafon_contact_resolution(organization, phone):
    matches = _megafon_contacts(organization, phone)
    if len(matches) == 1:
        return matches[0], matches[0].name
    if len(matches) > 1:
        return None, "Несколько клиентов"
    return None, ""

def _megafon_employee(organization, provider_user, extension=""):
    candidates = {
        str(provider_user or "").strip().casefold(),
        str(extension or "").strip().casefold(),
    }
    candidates.discard("")
    if not candidates:
        return None
    user_ids = OrganizationAccess.objects.filter(
        organization=organization
    ).values_list("user_id", flat=True)
    for user in User.objects.filter(pk__in=user_ids):
        identifiers = {
            user.username.strip().casefold(),
            user.get_full_name().strip().casefold(),
            user.email.strip().casefold(),
        }
        identifiers.discard("")
        if identifiers & candidates:
            return user
    return None


def _megafon_identity_employee_for_replay(
    organization,
    telephony,
    extension="",
    provider_user="",
):
    identity = None
    if extension:
        identity = (
            TelephonyEmployeeIdentity.objects.filter(
                organization=organization,
                connection=telephony,
                extension=extension,
            )
            .select_related("employee__user")
            .first()
        )
        if (
            identity
            and identity.external_user
            and provider_user
            and identity.external_user != provider_user
        ):
            return None, None
        if (
            identity
            and not identity.is_active
            and (
                not provider_user
                or not identity.external_user
                or identity.external_user != provider_user
            )
        ):
            # Inactive identities are historical evidence only. Require the
            # replay to carry the same provider user before repairing a legacy
            # call; new calls never use this read-only helper.
            return None, None
    elif provider_user:
        candidates = list(
            TelephonyEmployeeIdentity.objects.filter(
                organization=organization,
                connection=telephony,
                external_user=provider_user,
            )
            .select_related("employee__user")
            .order_by("pk")[:2]
        )
        if len(candidates) == 1:
            identity = candidates[0]

    if (
        identity
        and identity.employee_id
        and not identity.requires_manual_confirmation
    ):
        return identity.employee, identity.employee.user
    return None, None


def _megafon_started_at(value):
    raw = str(value or "").strip()
    if not raw:
        return timezone.now()
    parsed = None
    for value_format in ("%Y-%m-%d %H:%M:%S", "%Y%m%dT%H%M%SZ"):
        try:
            parsed = datetime.strptime(raw, value_format)
            break
        except ValueError:
            continue
    if parsed is None:
        raise ValueError("invalid_start")
    if raw.endswith("Z"):
        return parsed.replace(tzinfo=datetime_timezone.utc)
    try:
        provider_timezone = ZoneInfo(
            getattr(settings, "COMMUNICATION_TIME_ZONE", "UTC")
        )
    except ZoneInfoNotFoundError:
        provider_timezone = datetime_timezone.utc
    return timezone.make_aware(parsed, provider_timezone)


def _remember_megafon_recording_host(telephony, recording_ref):
    if not recording_ref:
        return
    try:
        parsed = urlsplit(recording_ref)
        hostname = parsed.hostname
        parsed.port
    except ValueError:
        return
    if (
        parsed.scheme != "https"
        or not hostname
        or parsed.port not in (None, 443)
        or parsed.username
        or parsed.password
        or not (hostname == "megapbx.ru" or hostname.endswith(".megapbx.ru"))
    ):
        return
    host = hostname.lower()
    hosts = telephony.recording_allowed_hosts
    if not isinstance(hosts, list):
        hosts = []
    normalized = [str(item).strip().lower() for item in hosts if isinstance(item, str) and item.strip()]
    if host in normalized:
        return
    normalized.append(host)
    TelephonyConnection.objects.filter(pk=telephony.pk).update(recording_allowed_hosts=normalized)
    telephony.recording_allowed_hosts = normalized


@csrf_exempt
@sensitive_post_parameters("crm_token")
@require_POST
def megafon_webhook(request, public_id):
    try:
        data = _megafon_payload(request)
    except ValueError as exc:
        return _error(str(exc))

    connection, telephony = _megafon_connection(request, public_id, data)
    if not connection:
        return _error("Invalid token", 401)

    cmd = str(data.get("cmd", "") or "").strip().lower()
    if cmd == "event":
        event_type = str(data.get("type", "") or "").strip().upper()
        phone = str(data.get("phone", "") or "").strip()
        extension = str(data.get("ext", "") or "").strip()
        provider_user = str(data.get("user", "") or "").strip()
        direction = str(data.get("direction", "") or "").strip().lower()
        call_id = str(data.get("callid", "") or "").strip()
        allowed_event_types = {
            "INCOMING",
            "ACCEPTED",
            "COMPLETED",
            "CANCELLED",
            "OUTGOING",
            "TRANSFERRED",
        }
        if event_type not in allowed_event_types:
            return _error("invalid_event_type")
        if not phone or len(phone) > 40:
            return _error("invalid_phone")
        if direction and direction not in {"in", "out"}:
            return _error("invalid_direction")
        if (
            len(extension) > 64
            or len(provider_user) > 255
            or len(call_id) > 255
        ):
            return _error("invalid_event")
        settings_data = dict(connection.settings or {})
        settings_data["megafon_last_event_at"] = timezone.now().isoformat()
        settings_data["megafon_last_event_type"] = event_type
        settings_data["megafon_last_event_phone"] = phone
        settings_data["megafon_last_event_ext"] = extension
        settings_data["megafon_last_event_user"] = provider_user
        settings_data["megafon_last_event_direction"] = direction
        settings_data["megafon_last_event_callid"] = call_id
        connection.settings = settings_data
        connection.save(update_fields=["settings"])
        historical_retry = bool(call_id) and PhoneCall.objects.filter(
            connection=telephony,
            external_id=call_id,
        ).exists()
        if not historical_retry:
            resolve_call_employee(
                connection.channel.organization,
                telephony,
                extension,
                provider_user,
            )
        client, contact_name = _megafon_contact_resolution(
            connection.channel.organization, phone
        )
        return JsonResponse({
            "accepted": True,
            "event": event_type,
            "contact_name": contact_name,
        })

    if cmd == "contact":
        phone = str(data.get("phone", "") or "").strip()
        client, contact_name = _megafon_contact_resolution(
            connection.channel.organization, phone
        )
        return JsonResponse({"contact_name": contact_name} if contact_name else {})

    if cmd != "history":
        return JsonResponse({"accepted": True, "ignored": True})

    call_id = str(data.get("callid", "") or "").strip()
    phone = str(data.get("phone", "") or "").strip()
    direction = str(data.get("type", "") or "").strip().lower()
    status = str(data.get("status", "") or "").strip()
    provider_user = str(data.get("user", "") or "").strip()
    extension = str(data.get("ext", "") or "").strip()
    recording_ref = str(data.get("link", "") or "").strip()

    if not call_id or len(call_id) > 255:
        return _error("invalid_callid")
    if not phone or len(phone) > 40:
        return _error("invalid_phone")
    if direction not in {PhoneCall.DIRECTION_IN, PhoneCall.DIRECTION_OUT}:
        return _error("invalid_type")
    if len(provider_user) > 255:
        return _error("invalid_user")
    if len(extension) > 64:
        return _error("invalid_ext")
    if len(recording_ref) > 500:
        return _error("invalid_link")

    try:
        duration_seconds = int(data.get("duration", 0))
    except (TypeError, ValueError):
        return _error("invalid_duration")
    if duration_seconds < 0 or duration_seconds > 7 * 24 * 60 * 60:
        return _error("invalid_duration")
    has_provider_start = bool(str(data.get("start") or "").strip())
    try:
        started_at = _megafon_started_at(data.get("start"))
    except ValueError as exc:
        return _error(str(exc))

    client, contact_name = _megafon_contact_resolution(
            connection.channel.organization, phone
        )
    result = (
        PhoneCall.RESULT_ANSWERED
        if status.casefold() == "success"
        else PhoneCall.RESULT_MISSED
    )

    with transaction.atomic():
        # Revalidate the authenticated account under the shared capture lock order.
        authenticated = (connection.channel_id, connection.channel.organization_id, connection.external_id, connection.api_token_hash, connection.channel.kind)
        locked_connection = ChannelConnection.objects.select_for_update().select_related("channel__organization").get(pk=connection.pk)
        current = (locked_connection.channel_id, locked_connection.channel.organization_id, locked_connection.external_id, locked_connection.api_token_hash, locked_connection.channel.kind)
        if current != authenticated or not locked_connection.is_active or not locked_connection.channel.is_active:
            raise ValueError("communication_connection_binding_changed")
        connection = locked_connection
        from .models import Organization
        Organization.objects.select_for_update().get(pk=connection.channel.organization_id)
        telephony = TelephonyConnection.objects.select_for_update().get(pk=telephony.pk)
        if not telephony.is_active or telephony.organization_id != connection.channel.organization_id or telephony.external_id != connection.external_id:
            raise ValueError("telephony_connection_binding_changed")
        existing_call = (
            PhoneCall.objects.select_for_update()
            .select_related("employee", "employee_profile", "client")
            .filter(
                connection=telephony,
                external_id=call_id,
            )
            .first()
        )
        from .services.internal_contact_numbers import conflicts_with_confirmed_peer
        if conflicts_with_confirmed_peer(connection.channel.organization, phone, existing_call):
            return JsonResponse({"accepted": True, "ignored": True, "reason": "peer_identity_conflict"})
        from .services.owner_call_privacy import exclude_before_save
        if exclude_before_save(connection=telephony, provider_user=provider_user, extension=extension,
                peer_phone=phone, occurred_at=started_at if has_provider_start else None, existing=existing_call):
            return JsonResponse({"accepted": True, "ignored": True, "reason": "private_call"})
        has_stored_provider_identity = existing_call and (
            existing_call.employee_profile_id
            or existing_call.provider_extension
            or existing_call.provider_user
        )
        if has_stored_provider_identity:
            employee_profile = existing_call.employee_profile
            employee = existing_call.employee
        elif existing_call:
            employee_profile, employee = _megafon_identity_employee_for_replay(
                connection.channel.organization,
                telephony,
                extension,
                provider_user,
            )
        else:
            employee_profile, employee = resolve_call_employee(
                connection.channel.organization,
                telephony,
                extension,
                provider_user,
                lock_identity=True,
            )
            unified_identity_exists = (
                not extension
                and bool(provider_user)
                and TelephonyEmployeeIdentity.objects.filter(
                    organization=connection.channel.organization,
                    connection=telephony,
                    external_user=provider_user,
                ).exists()
            )
            if employee is None and not extension and not unified_identity_exists:
                employee = _megafon_employee(
                    connection.channel.organization,
                    provider_user,
                    extension,
                )
        effective_employee = employee
        effective_employee_profile = employee_profile
        preserve_existing_ownership = existing_call and (
            existing_call.employee_profile_id
            or (
                existing_call.employee_id
                and (
                    existing_call.provider_extension
                    or existing_call.provider_user
                    or employee_profile is None
                )
            )
        )
        if preserve_existing_ownership:
            effective_employee = existing_call.employee
            effective_employee_profile = existing_call.employee_profile
        effective_provider_user = provider_user or (
            existing_call.provider_user if existing_call else ""
        )
        effective_provider_extension = extension or (
            existing_call.provider_extension if existing_call else ""
        )
        effective_client = client
        effective_contact_name = contact_name
        if existing_call and existing_call.client_id:
            # A replay from MegaFon must not undo a manual or otherwise trusted
            # CRM assignment already stored on the historical call.
            effective_client = existing_call.client
            effective_contact_name = (
                existing_call.contact_name
                or (existing_call.client.name if existing_call.client else "")
            )

        from .services.internal_contact_numbers import classify_external_receipt
        internal_rule, internal_pending = classify_external_receipt(connection.channel.organization,
            phone, started_at if has_provider_start else None, existing_call)
        phone_call, created = PhoneCall.objects.update_or_create(
            connection=telephony,
            external_id=call_id,
            defaults={
                "organization": connection.channel.organization,
                "employee": effective_employee,
                "employee_profile": effective_employee_profile,
                "provider_user": effective_provider_user,
                "provider_extension": effective_provider_extension,
                "client": effective_client,
                "contact_name": effective_contact_name,
                "phone_number": canonical_phone_value(phone),
                "direction": direction,
                "started_at": started_at if has_provider_start or not existing_call else existing_call.started_at,
                "duration_seconds": duration_seconds,
                "result": result,
                "recording_ref": (
                    recording_ref
                    or (existing_call.recording_ref if existing_call else "")
                ),
            },
        )
        if created and not has_provider_start and phone_call.sales_head_user_snapshot is not None:
            # Until the provider supplies a timestamp, authorization consults all
            # possible leadership periods prior to the first receipt.
            PhoneCall.objects.filter(pk=phone_call.pk).update(sales_head_user_snapshot=None)
            phone_call.sales_head_user_snapshot = None
        if (phone_call.internal_contact_number_id, phone_call.internal_number_pending) != (internal_rule, internal_pending):
            PhoneCall.objects.filter(pk=phone_call.pk).update(internal_contact_number_id=internal_rule,
                internal_number_pending=internal_pending)
            phone_call.internal_contact_number_id = internal_rule
            phone_call.internal_number_pending = internal_pending
        from .services.crm_inbox import capture_source, initialize_source, source_scope
        if created:
            initialize_source(phone_call, source_scope("call", phone_call, connection, telephony),
                occurred_at=started_at if has_provider_start else None, origin="live")
        elif phone_call.intake_scope:
            if phone_call.intake_scope != source_scope("call", phone_call, connection, telephony):
                raise ValueError("inbox_source_binding_changed")
            if has_provider_start:
                phone_call.intake_occurred_at = started_at
        if not phone_call.intake_occurred_at and not phone_call.undated_sales_head:
            from .services.department_structure import possible_sales_head
            phone_call.undated_sales_head = possible_sales_head(phone_call)
            if phone_call.undated_sales_head:
                PhoneCall.objects.filter(pk=phone_call.pk).update(undated_sales_head=phone_call.undated_sales_head)
        phone_call.save(update_fields=["intake_scope", "intake_cutover_at", "intake_occurred_at", "intake_received_at", "intake_origin", "intake_historical", "intake_revision_historical"])
        capture_source("call", phone_call)
        _remember_megafon_recording_host(telephony, recording_ref)
        settings_data = dict(connection.settings or {})
        settings_data["megafon_last_received_at"] = timezone.now().isoformat()
        settings_data["megafon_last_result"] = "created" if created else "updated"
        settings_data["megafon_last_history_user"] = provider_user
        settings_data["megafon_last_history_ext"] = extension
        settings_data["megafon_last_history_status"] = status
        connection.settings = settings_data
        connection.save(update_fields=["settings"])

        if recording_ref and not phone_call.recording_file:
            phone_call.recording_status = PhoneCall.RECORDING_PENDING
            phone_call.recording_error = ""
            phone_call.save(
                update_fields=["recording_status", "recording_error"]
            )

    recording_saved = False
    if (
        recording_ref
        and getattr(settings, "COMMUNICATION_RECORDING_DOWNLOAD_INLINE", True)
    ):
        recording_saved = download_call_recording(phone_call.pk)

    return JsonResponse({
        "accepted": True,
        "created": created,
        "call_id": phone_call.pk,
        "recording_saved": recording_saved,
    })
