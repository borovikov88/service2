from django.utils import timezone
import logging
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django import forms
from django.db import transaction
from django.db.models import Count, Q
from django.db.models.deletion import ProtectedError
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from urllib.parse import urlencode

from .client_crm_import import (
    request_client_apply,
    request_client_import_scan,
    resolve_import_candidate,
)
from .client_crm_models import (
    ClientCompanyLink,
    ClientBusinessRole,
    ClientContact,
    ClientCRMProfile,
    ClientImportCandidate,
    ClientImportRun,
    ClientOwnedObject,
)
from .client_queries import active_clients, readable_company_links
from .client_crm_ui import card_tab, card_url, relationship_results
from .phone_utils import format_phone
from .client_merge import merge_clients, merge_suggestions
from .communication_models import CommunicationAccess, PhoneCall
from .call_markers import annotate_missed_call_callbacks
from .models import Client, CrmItem, DataAuditLog, Organization, OrganizationAccess, Pool, ServiceTask
from .services.task_waiting_schedule import waiting_schedule_metadata
from .services.crm_permissions import crm_items_for_user
from .services.call_privacy import visible_calls_page
from .services.task_read_permissions import readable_tasks
from .services.contact_edit_access import contact_edit_roles


IMPORT_ROLES = {"owner", "admin"}
CLIENT_CARD_ROLES = {"owner", "admin", "service", "installer", "manager"}
SERVICE_ONLY_ROLES = {"service", "installer"}
logger = logging.getLogger(__name__)


class ClientOwnedObjectForm(forms.ModelForm):
    class Meta:
        model = ClientOwnedObject
        fields = ("object_type", "name", "address", "parameters", "notes")
        labels = {
            "object_type": "Тип объекта", "name": "Название", "address": "Адрес",
            "parameters": "Параметры", "notes": "Комментарий",
        }
        widgets = {
            "parameters": forms.Textarea(attrs={"rows": 3}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }


def _can_manage_import(user, organization_id):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    return OrganizationAccess.objects.filter(
        user=user,
        organization_id=organization_id,
        role__in=IMPORT_ROLES,
    ).exists()


def _client_org_roles(user, organization_id):
    if not user.is_authenticated or not user.is_active or not organization_id:
        return set()
    return set(
        OrganizationAccess.objects.filter(
            user=user,
            organization_id=organization_id,
        ).values_list("role", flat=True)
    )


def _can_view_client_card(user, client):
    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    roles = _client_org_roles(user, client.organization_id)
    return bool(roles & CLIENT_CARD_ROLES)


def _user_label(user):
    if not user:
        return ""
    return user.get_full_name() or user.username


def _relationships_revision(client):
    from .client_import_review import digest
    return digest(list(ClientCompanyLink.objects.filter(Q(company=client) | Q(person=client))
        .order_by("pk").values_list("pk", "position", "is_primary", "updated_at")))


@login_required
@transaction.atomic
def client_detail(request, client_id):
    if request.method == "POST":
        org_id = Client.objects.filter(pk=client_id).values_list("organization_id", flat=True).first()
        if org_id:
            Organization.objects.select_for_update().get(pk=org_id)
    client = get_object_or_404(
        Client.objects.select_related("organization"),
        pk=client_id,
    )
    if not _can_view_client_card(request.user, client):
        return HttpResponseForbidden()

    profile = ClientCRMProfile.objects.filter(client=client).select_related(
        "manager",
        "responsible",
        "merged_into",
    ).first()
    if profile and profile.merged_into_id:
        return redirect("client_detail", client_id=profile.merged_into_id)

    org_roles = (
        {"superuser"}
        if request.user.is_superuser
        else _client_org_roles(request.user, client.organization_id)
    )
    can_manage = bool(
        request.user.is_superuser
        or (org_roles & IMPORT_ROLES)
    )
    editor_roles = contact_edit_roles(request.user, client, lock=request.method == "POST")
    can_edit_contacts = bool(editor_roles)
    limited_editor = editor_roles == {"manager"}
    service_only = bool(
        org_roles & SERVICE_ONLY_ROLES
        and not (org_roles & {"owner", "admin", "manager"})
    )

    if request.method == "GET" and request.GET.get("lookup") == "relationships":
        if not (can_manage or can_edit_contacts):
            return HttpResponseForbidden()
        return relationship_results(client, request.GET.get("q", ""))

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        relationship_action = action in {"add_company_link", "update_company_link", "delete_company_link"}
        if not can_manage and not (can_edit_contacts and relationship_action):
            return HttpResponseForbidden()
        if limited_editor and relationship_action and request.POST.get("relationships_revision") != _relationships_revision(client):
            from django.http import HttpResponse
            return HttpResponse("Связи изменились. Обновите карточку.", status=409)

        def audit_relationship(link, action):
            DataAuditLog.objects.create(organization=client.organization, client=client, actor=request.user,
                entity_type="ClientCompanyLink", entity_id=str(link.pk), action=action,
                changed_fields=["company", "person", "position", "is_primary"])

        if action in {"save_person_phone", "link_person_user"}:
            from .services.contact_people import save_phone, link_person
            from django.core.exceptions import PermissionDenied, ValidationError
            from django.http import HttpResponse
            try:
                if action == "save_person_phone":
                    save_phone(request.user, client.pk, value=request.POST.get("phone", ""),
                        phone_type=request.POST.get("phone_type"), primary=request.POST.get("primary", "0"),
                        revision=request.POST.get("contacts_revision"))
                else:
                    link_person(request.user, client.pk, request.POST.get("user_id"))
            except PermissionDenied:
                return HttpResponseForbidden()
            except ValidationError:
                return HttpResponse("Проверьте данные и обновите карточку перед повтором.", status=409)
            return redirect(card_url(client.pk, "contacts"))

        if action == "set_internal_call_numbers":
            from .services.internal_contact_numbers import confirm_internal_numbers
            from django.core.exceptions import PermissionDenied, ValidationError
            from django.http import HttpResponse
            try:
                confirm_internal_numbers(request.user, client.pk, enabled=request.POST.get("enabled"),
                    revision=request.POST.get("internal_revision"))
            except PermissionDenied:
                return HttpResponseForbidden()
            except ValidationError as error:
                return HttpResponse(" ".join(error.messages), status=409, content_type="text/plain")
            return redirect(card_url(client.pk, "contacts"))

        if action == "set_personal_call_peer":
            from .services.owner_call_privacy import set_personal_peer
            from django.core.exceptions import PermissionDenied, ValidationError
            from django.http import HttpResponse
            try:
                set_personal_peer(request.user, client.pk, request.POST.get("enabled"), request.POST.get("privacy_revision"))
            except PermissionDenied:
                return HttpResponseForbidden()
            except ValidationError:
                return HttpResponse("Обновите карточку и проверьте номера.", status=409)
            return redirect(card_url(client.pk, "contacts"))

        if action == "save_profile":
            profile, _ = ClientCRMProfile.objects.get_or_create(client=client)

            def staff_user(raw_value):
                try:
                    user_id = int(raw_value or 0)
                except (TypeError, ValueError):
                    return None
                if not user_id or not client.organization_id:
                    return None
                return User.objects.filter(
                    pk=user_id,
                    organizationaccess__organization_id=client.organization_id,
                    organizationaccess__role__in=CLIENT_CARD_ROLES,
                    is_active=True,
                ).distinct().first()

            manager = staff_user(request.POST.get("manager"))
            responsible = staff_user(request.POST.get("responsible"))
            profile.manager = manager
            profile.responsible = responsible
            profile.notes = (request.POST.get("notes") or "").strip()
            profile.save(
                update_fields=[
                    "manager",
                    "responsible",
                    "notes",
                    "updated_at",
                ]
            )
            messages.success(request, "Карточка клиента обновлена.")
            return redirect("client_detail", client_id=client.id)

        if action == "add_owned_object":
            form = ClientOwnedObjectForm(request.POST)
            if form.is_valid():
                item = form.save(commit=False)
                item.client = client
                item.save()
                messages.success(request, "Объект клиента добавлен.")
            else:
                messages.error(request, "Проверьте тип и данные объекта клиента.")
            return redirect(card_url(client.id, "objects"))

        if action == "delete_owned_object":
            try:
                object_id = int(request.POST.get("object_id") or 0)
            except (TypeError, ValueError):
                object_id = 0
            try:
                ClientOwnedObject.objects.filter(client=client, pk=object_id).delete()
            except ProtectedError:
                messages.error(request, "Объект используется в сделке и сохранён для её истории.")
            else:
                messages.success(request, "Объект клиента удалён.")
            return redirect(card_url(client.id, "objects"))

        if action in {"set_supplier", "set_contact_role"}:
            from .services.contact_roles import set_role
            from django.core.exceptions import PermissionDenied, ValidationError
            try:
                role_code = "supplier" if action == "set_supplier" else request.POST.get("role")
                set_role(request.user, client.pk, role_code, request.POST.get("enabled"), request.POST.get("revision"))
            except PermissionDenied:
                return HttpResponseForbidden()
            except ValidationError:
                from django.http import HttpResponse
                return HttpResponse("Карточка изменилась. Обновите её и повторите действие.", status=409)
            return redirect(card_url(client.pk))

        if action in {"add_company_link", "update_company_link", "delete_company_link"}:
            if not active_clients().filter(pk=client.pk, client_type__in=["legal", "private"]).exists():
                return HttpResponseForbidden()

        if action == "add_company_link":
            try:
                related_id = int(request.POST.get("related_client") or 0)
            except (TypeError, ValueError):
                related_id = 0
            expected_type = "private" if client.client_type == "legal" else "legal"
            related = active_clients(
                Client.objects.filter(
                    pk=related_id,
                    organization_id=client.organization_id,
                    client_type=expected_type,
                )
            ).first()
            if related is None:
                messages.error(request, "Не удалось найти клиента для связи.")
                return redirect(card_url(client.id, "contacts"))
            company = client if client.client_type == "legal" else related
            person = related if client.client_type == "legal" else client
            is_primary = request.POST.get("is_primary") == "1"
            if limited_editor and (ClientCompanyLink.objects.filter(company=company, person=person, automatic=True).exists()
                    or is_primary and ClientCompanyLink.objects.filter(company=company, automatic=True, is_primary=True).exists()):
                return HttpResponseForbidden()
            link, created = ClientCompanyLink.objects.get_or_create(
                company=company,
                person=person,
                defaults={
                    "position": (request.POST.get("position") or "").strip()[:160],
                    "is_primary": is_primary,
                    "source": ClientCompanyLink.SOURCE_MANUAL,
                    "automatic": False,
                },
            )
            if not created:
                link.position = (request.POST.get("position") or "").strip()[:160]
                link.is_primary = is_primary
                link.save(update_fields=["position", "is_primary", "updated_at"])
            if is_primary:
                readable_company_links(request.user).filter(company=company).exclude(pk=link.pk).update(
                    is_primary=False
                )
            audit_relationship(link, "create" if created else "update")
            messages.success(request, "Связь добавлена.")
            return redirect(card_url(client.id, "contacts"))

        if action in {"update_company_link", "delete_company_link"}:
            try:
                link_id = int(request.POST.get("link_id") or 0)
            except (TypeError, ValueError):
                link_id = 0
            link_filter = Q(company=client) if client.client_type == "legal" else Q(person=client)
            link = readable_company_links(request.user).filter(link_filter, pk=link_id).first()
            if link is None:
                return HttpResponseForbidden()
            if limited_editor and (link.automatic or request.POST.get("is_primary") == "1"
                    and link.company.person_links.filter(automatic=True, is_primary=True).exists()):
                return HttpResponseForbidden()
            if action == "delete_company_link":
                if link.automatic:
                    messages.error(
                        request,
                        "Автоматическую связь ИП из 1С нельзя удалить вручную.",
                    )
                else:
                    audit_relationship(link, "delete")
                    link.delete()
                    messages.success(request, "Связь удалена.")
                return redirect(card_url(client.id, "contacts"))
            link.position = (request.POST.get("position") or "").strip()[:160]
            link.is_primary = request.POST.get("is_primary") == "1"
            link.save(update_fields=["position", "is_primary", "updated_at"])
            if link.is_primary:
                readable_company_links(request.user).filter(company=link.company).exclude(pk=link.pk).update(
                    is_primary=False
                )
            audit_relationship(link, "update")
            messages.success(request, "Связь обновлена.")
            return redirect(card_url(client.id, "contacts"))

        return HttpResponseForbidden()

    contacts = list(
        ClientContact.objects.filter(client=client).order_by(
            "kind",
            "-is_primary",
            "id",
        )
    )
    phones = [item for item in contacts if item.kind == ClientContact.KIND_PHONE]
    emails = [item for item in contacts if item.kind == ClientContact.KIND_EMAIL]
    client.phone_display = format_phone(client.phone)
    for item in phones:
        item.display_value = format_phone(item.value)

    if client.client_type == "legal":
        relationship_links = list(
            readable_company_links(request.user).filter(company=client)
            .select_related("person", "person__crm_profile")
            .order_by("-is_primary", "person__name", "id")
        )
        relationship_mode = "people"
    else:
        relationship_links = list(
            readable_company_links(request.user).filter(person=client)
            .select_related("company", "company__crm_profile")
            .order_by("-is_primary", "company__name", "id")
        )
        relationship_mode = "companies"

    for link in relationship_links:
        related = link.person if relationship_mode == "people" else link.company
        related.phone_display = format_phone(related.phone)

    pools = list(
        Pool.objects.filter(client=client, is_deleted=False)
        .order_by("address", "id")
    )
    owned_objects = list(ClientOwnedObject.objects.filter(client=client))

    tasks_qs = (
        ServiceTask.objects.filter(
            Q(client=client) | Q(pool__client=client)
        )
        .select_related(
            "pool",
            "primary_responsible",
            "created_by",
        )
        .prefetch_related("responsibles")
        .distinct()
        .order_by("-updated_at", "-id")
    )
    if not request.user.is_superuser and not can_manage:
        tasks_qs = tasks_qs.filter(
            Q(visibility=ServiceTask.VISIBILITY_PUBLIC)
            | Q(created_by=request.user)
            | Q(primary_responsible=request.user)
            | Q(responsibles=request.user)
        ).distinct()
    visible_task_candidates = readable_tasks(
        tasks_qs.filter(organization_id=client.organization_id),
        request.user,
        allow_preview=True,
    )
    active_tasks_count = sum(
        not task.is_archived
        and task.status not in {
            ServiceTask.STATUS_DONE,
            ServiceTask.STATUS_CANCELLED,
        }
        for task in visible_task_candidates
    )
    tasks = visible_task_candidates[:50]
    for task in tasks:
        task.responsible_label = _user_label(task.primary_responsible) or ", ".join(
            filter(None, (_user_label(user) for user in task.responsibles.all()))
        )
        task.status_label = task.get_status_display()
        task.type_label = task.get_task_type_display()
        schedule = waiting_schedule_metadata(task)
        if schedule.get("schedule_kind") == "no_appointment":
            task.schedule_display = "Дата не согласована"
        elif schedule.get("schedule_kind") == "internal_check":
            task.schedule_display = f"Контроль: {task.start_date:%d.%m.%Y}"
        else:
            task.schedule_display = task.start_date.strftime("%d.%m.%Y")

    crm_item_qs = crm_items_for_user(request.user, client.organization).filter(
        Q(client=client) | Q(pool__client=client)
    ).exclude(
        is_archived=True,
        archived_reason=CrmItem.ARCHIVE_REASON_DELETED,
    )
    if service_only:
        crm_item_qs = crm_item_qs.filter(direction=CrmItem.DIRECTION_SERVICE)
    open_crm_count = crm_item_qs.filter(is_archived=False).distinct().count()
    crm_items = list(
        crm_item_qs
        .select_related("pool", "responsible")
        .distinct()
        .order_by("-updated_at", "-id")[:50]
    )

    calls = []
    calls_total = 0
    can_view_calls = False
    if client.organization_id:
        communication_access = CommunicationAccess.objects.filter(
            organization_id=client.organization_id,
            user=request.user,
        ).first()
        is_org_admin = bool(org_roles & IMPORT_ROLES)
        can_view_all_calls = bool(
            request.user.is_superuser
            or is_org_admin
            or (communication_access and communication_access.can_view_all_calls)
        )
        can_view_own_calls = bool(
            communication_access and communication_access.can_view_own_calls
        )
        if can_view_all_calls or can_view_own_calls:
            # Resolve the current phone directory only within the caller's
            # visible history; never assign old calls as a side effect of GET.
            from .communication_crm import resolved_calls_for_client

            call_qs = PhoneCall.objects.filter(organization_id=client.organization_id)
            if not (request.user.is_superuser or is_org_admin):
                # Uploaded audio is an owner/admin archive, not staff call history.
                call_qs = call_qs.filter(source_kind=PhoneCall.SOURCE_TELEPHONY)
            from .services.call_access import scope_calls
            call_qs = scope_calls(request.user, client.organization, call_qs)
            call_qs = resolved_calls_for_client(call_qs, client).select_related(
                "employee", "peer_employee", "analysis",
            ).order_by("-started_at", "-pk")
            calls, calls_total = visible_calls_page(
                call_qs,
                page_size=50,
                chunk_size=200,
                count_all=True,
            )
            can_view_calls = True

    annotate_missed_call_callbacks(calls, client.organization_id, user=request.user)
    for call in calls:
        minutes, seconds = divmod(call.duration_seconds or 0, 60)
        call.duration_display = f"{minutes}:{seconds:02d}"
        call.analysis_obj = getattr(call, "analysis", None)
        call.phone_display = format_phone(call.phone_number)
    staff_options = []
    if can_manage and client.organization_id:
        staff_options = list(
            User.objects.filter(
                organizationaccess__organization_id=client.organization_id,
                organizationaccess__role__in=CLIENT_CARD_ROLES,
                is_active=True,
            )
            .distinct()
            .order_by("first_name", "last_name", "username")
        )

    if profile and profile.legal_form == ClientCRMProfile.LEGAL_FORM_IP:
        client_kind_label = "ИП"
    elif client.client_type == "legal":
        client_kind_label = "Юридическое лицо"
    else:
        client_kind_label = "Физическое лицо"

    next_url = reverse("client_detail", kwargs={"client_id": client.id})
    new_task_url = reverse("task_create") + "?" + urlencode(
        {"client": client.id, "next": next_url}
    )
    from .communication_services import conversation_capability
    from .communication_models import CommunicationChannel, Conversation, ConversationMessage
    from .services.contact_people import phone_revision, phone_rows
    from .avito_contact_phones import suggested_phones
    saved_phones = phone_rows(client)
    avito_phone_suggestions = []
    client_conversations = []
    max_phone_contacts = []
    if conversation_capability(request.user, "can_view_conversations", client.organization):
        client_conversations = list(Conversation.objects.filter(client=client, organization_id=client.organization_id,
            connection__channel__organization_id=client.organization_id,
            connection__channel__kind__in=CommunicationChannel.MESSAGE_KINDS).select_related("connection__channel").order_by("-last_message_at")[:30])
        if client_conversations:
            avito_phone_suggestions = suggested_phones(request.user, client, saved_phones)
        seen_connections = set()
        shared = ConversationMessage.objects.filter(
            conversation__client=client, conversation__organization_id=client.organization_id,
            conversation__connection__channel__organization_id=client.organization_id,
            conversation__connection__channel__kind=CommunicationChannel.KIND_MAX,
            direction=ConversationMessage.DIRECTION_IN, max_details__shared_phone__isnull=False,
        ).order_by("-created_at", "-pk").values_list(
            "conversation__connection_id", "conversation__uuid", "max_details",
        )[:30]
        for connection_id, conversation_uuid, details in shared:
            number = details.get("shared_phone")
            if not number or connection_id in seen_connections:
                continue
            seen_connections.add(connection_id)
            max_phone_contacts.append((conversation_uuid, number))
    pending_communications = []
    if calls or client_conversations:
        from .services.crm_commercial_access import can_view_team_deals
        from .services.crm_communication_routing import pending_routes, readable_routes
        if can_view_team_deals(request.user, client.organization):
            message_ids = ConversationMessage.objects.filter(
                conversation_id__in=[conversation.pk for conversation in client_conversations]).values("pk")
            pending_communications = list(pending_routes(readable_routes(request.user, client.organization), client.organization)
                .filter(Q(inbox__source_type="call", inbox__source_id__in=[call.pk for call in calls])
                    | Q(inbox__source_type="message", inbox__source_id__in=message_ids))
                .select_related("inbox").order_by("-pk")[:10])

    from .client_crm_ui import inline_editor_context
    from .client_crm_models import OrganizationPersonLink
    from .services.call_processing_settings import settings_allowed
    from .services.owner_call_privacy import contact_state
    from .services.crm_recurring_effective import attach_terms
    attach_terms(pools, timezone.localdate(), timezone.localdate())
    personal_call_state = contact_state(request.user, client) if client.client_type == "private" and settings_allowed(request.user, client.organization) else None
    from .services.internal_contact_numbers import internal_state
    internal_numbers = internal_state(client) if settings_allowed(request.user, client.organization) else None
    roles_by_code = {role.role: role for role in ClientBusinessRole.objects.filter(client=client)}
    contact_roles = [{"code": code, "label": label,
        "active": bool(roles_by_code.get(code) and roles_by_code[code].active),
        "revision": roles_by_code[code].revision if code in roles_by_code else 0,
    } for code, label in ClientBusinessRole.ROLE_CHOICES]
    return render(
        request,
        "pool_service/client_detail.html",
        {
            "client": client,
            **(inline_editor_context(client, profile, limited=limited_editor) if can_edit_contacts else {}),
            "client_conversations": client_conversations,
            "max_phone_contacts": max_phone_contacts,
            "avito_phone_suggestions": avito_phone_suggestions,
            "pending_communications": pending_communications,
            "profile": profile,
            "client_kind_label": client_kind_label,
            "phones": phones,
            "phone_revision": phone_revision(client) if can_edit_contacts else "",
            "phone_rows": saved_phones,
            "can_manage_phones": can_edit_contacts,
            "merge_history": client.merge_records.select_related("actor").order_by("-created_at")[:10] if can_manage else [],
            "person_user_link": OrganizationPersonLink.objects.filter(person=client, organization_id=client.organization_id).select_related("user", "employee").first() if can_manage else None,
            "personal_call_state": personal_call_state,
            "internal_numbers": internal_numbers,
            "emails": emails,
            "relationship_links": relationship_links,
            "relationship_mode": relationship_mode,
            "card_tab": card_tab(request.GET.get("tab")),
            "pools": pools,
            "owned_objects": owned_objects,
            "owned_object_form": ClientOwnedObjectForm(),
            "client_object_count": len(pools) + len(owned_objects),
            "tasks": tasks,
            "crm_items": crm_items,
            "calls": calls,
            "calls_total": calls_total,
            "can_view_calls": can_view_calls,
            "can_manage": can_manage,
            "can_edit_contacts": can_edit_contacts,
            "limited_contact_editor": limited_editor,
            "relationships_revision": _relationships_revision(client) if limited_editor else "",
            "supplier_role": roles_by_code.get("supplier"),
            "contact_roles": contact_roles,
            "can_view_object_finance": bool(
                request.user.is_superuser
                or (org_roles & {"owner", "admin", "manager"})
            ),
            "staff_options": staff_options,
            "active_tasks_count": active_tasks_count,
            "open_crm_count": open_crm_count,
            "new_task_url": new_task_url,
            "page_title": None,
            "page_subtitle": None,
            "active_tab": "clients",
            "show_search": False,
            "show_add_button": False,
            "add_url": None,
        },
    )


@login_required
def client_onec_import(request):
    try:
        organization_id = int(getattr(settings, "ONEC_ODATA_TARGET_ORGANIZATION_ID", "") or 0)
    except (TypeError, ValueError):
        organization_id = 0
    if not organization_id or not _can_manage_import(request.user, organization_id):
        return HttpResponseForbidden()

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "scan":
            try:
                run, started = request_client_import_scan(request.user)
            except Exception:
                logger.exception("Failed to enqueue 1C client import")
                messages.error(
                    request,
                    "Не удалось запустить обновление из 1С. Попробуйте ещё раз после обновления страницы.",
                )
                return redirect("client_onec_import")
            if started:
                messages.success(
                    request,
                    "Обновление из 1С запущено. Можно закрыть страницу или открыть её на другом компьютере — процесс продолжится на сервере.",
                )
            elif run.status in {
                ClientImportRun.STATUS_PENDING,
                ClientImportRun.STATUS_RUNNING,
                ClientImportRun.STATUS_APPLYING,
            }:
                messages.info(
                    request,
                    (
                        "Импорт клиентов уже выполняется."
                        if run.status == ClientImportRun.STATUS_APPLYING
                        else "Обновление из 1С уже выполняется. Повторный запуск не создан."
                    ),
                )
            else:
                messages.error(
                    request,
                    run.error or "Не удалось запустить обновление из 1С.",
                )
            return redirect("client_onec_import")
        if action == "resolve":
            if ClientImportRun.objects.filter(
                organization_id=organization_id,
                status__in=[
                    ClientImportRun.STATUS_PENDING,
                    ClientImportRun.STATUS_RUNNING,
                    ClientImportRun.STATUS_APPLYING,
                ],
            ).exists():
                messages.warning(
                    request,
                    "Дождитесь завершения текущего обновления или импорта клиентов.",
                )
                return redirect("client_onec_import")
            try:
                candidate_id = int(request.POST.get("candidate_id") or 0)
            except (TypeError, ValueError):
                return HttpResponseForbidden()
            if not ClientImportCandidate.objects.filter(pk=candidate_id, organization_id=organization_id).exists():
                return HttpResponseForbidden()
            resolution = (request.POST.get("resolution") or "").strip()
            try:
                candidate = resolve_import_candidate(
                    candidate_id,
                    resolution,
                    request.user,
                )
            except (ClientImportCandidate.DoesNotExist, ValueError) as exc:
                messages.error(request, str(exc) or "Не удалось сохранить решение.")
            else:
                messages.success(
                    request,
                    f"{candidate.name}: решение сохранено.",
                )
            status = (request.POST.get("return_status") or "").strip()
            return_manual = (request.POST.get("return_manual") or "").strip() == "1"
            url = reverse("client_onec_import")
            if return_manual:
                url = f"{url}?manual=1"
            elif status in dict(ClientImportCandidate.STATUS_CHOICES):
                url = f"{url}?status={status}"
            return redirect(url)

        if action == "apply":
            try:
                run, started = request_client_apply()
            except ValueError as exc:
                messages.warning(request, str(exc))
            except Exception:
                logger.exception("Failed to enqueue 1C client apply")
                messages.error(
                    request,
                    "Не удалось запустить импорт клиентов. Обновите страницу и попробуйте ещё раз.",
                )
            else:
                if started:
                    messages.success(
                        request,
                        "Импорт готовых клиентов запущен на сервере. Можно закрыть страницу — процесс продолжится.",
                    )
                elif run.status == ClientImportRun.STATUS_APPLYING:
                    messages.info(request, "Импорт клиентов уже выполняется.")
                else:
                    messages.info(request, "Готовых карточек для импорта больше нет.")
            return redirect("client_onec_import")
        return HttpResponseForbidden()

    latest_run = (
        ClientImportRun.objects.filter(organization_id=organization_id)
        .order_by("-requested_at", "-id")
        .first()
    )
    import_active = bool(
        latest_run
        and latest_run.status in {
            ClientImportRun.STATUS_PENDING,
            ClientImportRun.STATUS_RUNNING,
            ClientImportRun.STATUS_APPLYING,
        }
    )

    candidates = ClientImportCandidate.objects.filter(
        organization_id=organization_id,
    ).select_related("matched_client")
    summary = {
        item["status"]: item["count"]
        for item in candidates.values("status").annotate(count=Count("id"))
    }
    kinds = {
        item["source_kind"]: item["count"]
        for item in candidates.values("source_kind").annotate(count=Count("id"))
    }
    current_status = request.GET.get("status", "").strip()
    manual_only = (request.GET.get("manual") or "").strip() == "1"
    if manual_only:
        candidates = candidates.exclude(
            resolution=ClientImportCandidate.RESOLUTION_AUTO
        )
        current_status = ""
    elif current_status in dict(ClientImportCandidate.STATUS_CHOICES):
        candidates = candidates.filter(status=current_status)
    else:
        current_status = ""

    manual_count = ClientImportCandidate.objects.filter(
        organization_id=organization_id
    ).exclude(resolution=ClientImportCandidate.RESOLUTION_AUTO).count()

    return render(
        request,
        "pool_service/client_onec_import.html",
        {
            "page_title": "Импорт клиентов из 1С",
            "page_subtitle": "Предпросмотр и безопасное сопоставление покупателей 1С с CRM",
            "active_tab": "clients",
            "summary": summary,
            "kinds": kinds,
            "current_status": current_status,
            "manual_only": manual_only,
            "manual_count": manual_count,
            "candidates": candidates.order_by("name")[:500],
            "total_candidates": ClientImportCandidate.objects.filter(
                organization_id=organization_id
            ).count(),
            "ready_count": summary.get(ClientImportCandidate.STATUS_READY, 0),
            "latest_run": latest_run,
            "import_active": import_active,
            "can_apply": bool(
                latest_run
                and latest_run.status == ClientImportRun.STATUS_SUCCESS
                and summary.get(ClientImportCandidate.STATUS_READY, 0)
            ),
            "show_search": False,
            "show_add_button": False,
            "add_url": None,
        },
    )



@login_required
def client_merge_index(request):
    try:
        organization_id = int(
            getattr(settings, "ONEC_ODATA_TARGET_ORGANIZATION_ID", "") or 0
        )
    except (TypeError, ValueError):
        organization_id = 0
    if not organization_id or not _can_manage_import(request.user, organization_id):
        return HttpResponseForbidden()

    if request.method == "POST":
        if ClientImportRun.objects.filter(
            organization_id=organization_id,
            status__in=[
                ClientImportRun.STATUS_PENDING,
                ClientImportRun.STATUS_RUNNING,
                ClientImportRun.STATUS_APPLYING,
            ],
        ).exists():
            messages.warning(
                request,
                "Дождитесь завершения обновления или импорта клиентов перед объединением.",
            )
            return redirect("client_merge_index")
        try:
            source_id = int(request.POST.get("source_id") or 0)
            target_id = int(request.POST.get("target_id") or 0)
        except (TypeError, ValueError):
            messages.error(request, "Некорректный выбор клиента.")
            return redirect("client_merge_index")
        try:
            result = merge_clients(
                source_id,
                target_id,
                organization_id=organization_id,
                actor=request.user,
            )
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            moved_total = sum(result["moved"].values())
            messages.success(
                request,
                f"Карточки объединены. Перенесено связанных записей: {moved_total}.",
            )
        return redirect("client_merge_index")

    merge_blocked = ClientImportRun.objects.filter(
        organization_id=organization_id,
        status__in=[
            ClientImportRun.STATUS_PENDING,
            ClientImportRun.STATUS_RUNNING,
            ClientImportRun.STATUS_APPLYING,
        ],
    ).exists()

    legacy_qs = (
        Client.objects.filter(
            organization_id=organization_id,
            pool__isnull=False,
        )
        .filter(
            Q(crm_profile__isnull=True)
            | Q(
                crm_profile__onec_ref__isnull=True,
                crm_profile__merged_into__isnull=True,
            )
        )
        .annotate(pool_count=Count("pool", distinct=True))
        .distinct()
        .order_by("name", "id")
    )

    canonical_qs = (
        Client.objects.filter(
            organization_id=organization_id,
            crm_profile__onec_ref__isnull=False,
            crm_profile__merged_into__isnull=True,
        )
        .select_related("crm_profile")
        .order_by("name", "id")
    )
    canonical = list(canonical_qs)

    selected_source = None
    source_raw = (request.GET.get("source") or "").strip()
    if source_raw:
        try:
            source_id = int(source_raw)
        except ValueError:
            source_id = 0
        if source_id:
            selected_source = legacy_qs.filter(pk=source_id).first()

    q = (request.GET.get("q") or "").strip()
    target_results = []
    suggestions = []
    if selected_source:
        if q:
            target_results = list(
                canonical_qs.filter(
                    Q(name__icontains=q)
                    | Q(company_name__icontains=q)
                    | Q(phone__icontains=q)
                    | Q(inn__icontains=q)
                )[:50]
            )
        else:
            suggestions = merge_suggestions(selected_source, canonical, limit=5)

    legacy_clients = list(legacy_qs)
    for client in legacy_clients:
        client.object_preview = list(
            Pool.objects.filter(client=client, is_deleted=False)
            .order_by("address", "id")
            .values_list("address", flat=True)[:3]
        )

    selected_pools = []
    if selected_source:
        selected_pools = list(
            Pool.objects.filter(client=selected_source, is_deleted=False)
            .order_by("address", "id")
        )

    return render(
        request,
        "pool_service/client_merge.html",
        {
            "page_title": "Объединение клиентов",
            "page_subtitle": "Перенос старых карточек Service2 на клиентов из 1С",
            "active_tab": "clients",
            "legacy_clients": legacy_clients,
            "selected_source": selected_source,
            "selected_pools": selected_pools,
            "suggestions": suggestions,
            "target_results": target_results,
            "q": q,
            "canonical_count": len(canonical),
            "merge_blocked": merge_blocked,
            "show_search": False,
            "show_add_button": False,
            "add_url": None,
        },
    )



@login_required
def client_merge_search(request):
    try:
        organization_id = int(
            getattr(settings, "ONEC_ODATA_TARGET_ORGANIZATION_ID", "") or 0
        )
    except (TypeError, ValueError):
        organization_id = 0
    if not organization_id or not _can_manage_import(request.user, organization_id):
        return HttpResponseForbidden()

    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"results": []})

    queryset = active_clients(
        Client.objects.filter(
            organization_id=organization_id,
            crm_profile__onec_ref__isnull=False,
        )
    ).filter(
        Q(name__icontains=q)
        | Q(company_name__icontains=q)
        | Q(phone__icontains=q)
        | Q(inn__icontains=q)
    ).order_by("name", "id")[:30]

    return JsonResponse(
        {
            "results": [
                {
                    "id": client.id,
                    "name": client.name,
                    "phone": client.phone or "",
                    "inn": client.inn or "",
                    "client_type": client.client_type,
                }
                for client in queryset
            ]
        }
    )
