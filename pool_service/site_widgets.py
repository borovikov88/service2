"""Install and operate a tenant's public website consultant."""
import hashlib
import json
import re
import secrets
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import communication_api
from .communication_models import ChannelConnection, CommunicationAccess, CommunicationChannel, Conversation
from .communication_services import conversation_capability, receive_message
from .communication_views import _communication_provider_channel, _context
from .models import Employee, Organization, OrganizationAccess
from .phone_utils import canonical_phone_value, normalize_phone

SESSION_AGE = 12 * 3600
SESSION_SALT = "public-website-chat.v1"
DEFAULT_GREETING = "Здравствуйте! Чем можем помочь?"
PAGE_URL_LIMIT = 2048
# Shared with the embed so it omits private paths and unrelated query values before sending.
PRIVATE_PAGE_PATH = (r"/(?:wp-admin|wp-login\.php|wp-activate\.php|accounts?|my-account|auth|oauth2?|sso|"
                     r"login|sign-in|magic(?:-link)?|password(?:[-_]reset)?|(?:reset|lost|forgot)[-_]?password|"
                     r"reset|recover(?:y)?|invit(?:e|ation)s?|accept-invite|activate|verify(?:-email)?|"
                     r"order-(?:pay|received)|token)(?:/|$)")
TRACKING_PARAM = r"^(?:utm_[a-z0-9_]+|gclid|yclid|fbclid|msclkid|_ga|_gl|_openstat)$"
INDEX_PAGE = r"(?:^/$|/index\.(?:php|html?)$)"
PAGE_QUERY = {
    "route": (r"(?:common/home|product/(?:product|category|manufacturer(?:/info)?|special|search|compare)"
              r"|information/(?:information|contact|sitemap)|checkout/(?:cart|checkout|success)"
              r"|account/(?:login|register|account))"),
    **dict.fromkeys(("product_id", "category_id", "information_id", "manufacturer_id",
                     "p", "page_id", "attachment_id", "cat", "paged", "page", "id"),
                    r"[1-9][0-9]{0,11}"),
    **dict.fromkeys(("category_name", "tag", "product", "product_cat", "product_tag"),
                    r"[a-zA-Z0-9А-Яа-яЁё][a-zA-Z0-9А-Яа-яЁё_-]{0,119}"),
    "post_type": r"(?:post|page|product|attachment)",
    "path": r"[1-9][0-9]{0,11}(?:_[1-9][0-9]{0,11}){0,9}",
}
PAGE_CONTEXT = {"query": PAGE_QUERY, "private_path": PRIVATE_PAGE_PATH, "index_path": INDEX_PAGE,
                "tracking_param": TRACKING_PARAM, "max_length": PAGE_URL_LIMIT}
HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def clean_origin(value):
    """One HTTPS origin. Ignore a sole trailing slash and canonicalize IDNs."""
    try:
        raw = value.strip()
        if not raw or re.search(r"[\s\\@?#]", raw):
            raise ValueError
        parsed = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower()
        if parsed.scheme != "https" or parsed.path not in ("", "/") or not HOST.fullmatch(host):
            raise ValueError
        port = parsed.port
        if parsed.netloc.endswith(":") or port == 0:
            raise ValueError
        return "https://" + host + (f":{port}" if port and port != 443 else "")
    except (ValueError, UnicodeError):
        raise ValidationError("Укажите домен сайта, например example.ru, без пути к странице.") from None


class WidgetForm(forms.Form):
    name = forms.CharField(label="Название сайта в CRM", max_length=120)
    origin = forms.CharField(label="Адрес сайта", max_length=250)
    title = forms.CharField(label="Заголовок консультанта", max_length=90)
    greeting = forms.CharField(label="Приветствие", max_length=450, widget=forms.Textarea(attrs={"rows": 2}))
    max_url = forms.CharField(label="Ссылка на MAX", max_length=240, required=False,
                              help_text="Оставьте пустым, чтобы принимать сообщения только на сайте.")
    enabled = forms.BooleanField(label="Показывать консультанта на сайте", required=False)
    revision = forms.CharField(required=False, widget=forms.HiddenInput)

    def clean_origin(self):
        return clean_origin(self.cleaned_data["origin"])

    def clean_max_url(self):
        value = self.cleaned_data["max_url"].rstrip("/")
        if value and not re.fullmatch(r"https://max\.ru/[A-Za-z0-9_\-]+", value):
            raise ValidationError("Введите ссылку вида https://max.ru/имя_бота.")
        return value


def widget_options(connection):
    value = (connection.settings or {}).get("site_widget")
    return value if isinstance(value, dict) else {}


def revision(connection):
    data = [connection.name, widget_options(connection)]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def website_connections(org):
    return ChannelConnection.objects.select_related("channel__organization").filter(
        channel__organization=org, channel__kind=CommunicationChannel.KIND_WEBSITE)


@transaction.atomic
def save_widget(org, form, *, actor, connection_id=None):
    # Serialize duplicate site creation and concurrent settings edits inside the tenant.
    q = website_connections(org)
    connection = get_object_or_404(q.select_for_update(), pk=connection_id) if connection_id else None
    Organization.objects.select_for_update().get(pk=org.pk)
    if actor is not None:
        actor = get_object_or_404(get_user_model().objects.select_for_update(), pk=actor.pk)
        membership = OrganizationAccess.objects.select_for_update().filter(organization=org, user=actor)
        if not list(membership.values_list("pk", flat=True)):
            raise PermissionDenied
        for model in (Employee, CommunicationAccess):
            list(model.objects.select_for_update().filter(organization=org, user=actor).values_list("pk", flat=True))
        if not conversation_capability(actor, "can_manage_channels", org):
            raise PermissionDenied
    data = form.cleaned_data
    if connection and data["revision"] != revision(connection):
        raise ValidationError("Настройки уже изменились. Обновите страницу.")
    same = q.filter(settings__site_widget__origin=data["origin"])
    if connection:
        same = same.exclude(pk=connection.pk)
    if same.exists():
        raise ValidationError("Для этого адреса уже есть консультант. Откройте его настройки.")
    if not connection:
        channel = _communication_provider_channel(org, CommunicationChannel.KIND_WEBSITE)
        external = f"widget-{secrets.token_hex(12)}"
        connection = ChannelConnection(channel=channel, external_id=external)
    connection.name = data["name"]
    connection.settings = {**(connection.settings or {}), "site_widget": {
        key: data[key] for key in ("origin", "title", "greeting", "max_url", "enabled")
    }}
    connection.save()
    return connection


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def settings_view(request, connection_id=None):
    from .site_widget_packages import embed_tag
    org = _context(request, "can_manage_channels")
    con = get_object_or_404(website_connections(org), pk=connection_id) if connection_id else None
    initial = {"title": f"Консультант «{org.name}»"[:90], "greeting": DEFAULT_GREETING, "enabled": True}
    if con:
        initial.update(widget_options(con), name=con.name, revision=revision(con))
    form = WidgetForm(request.POST if request.method == "POST" else None, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            con = save_widget(org, form, actor=request.user, connection_id=connection_id)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect(reverse("site_widget_settings", args=[con.pk]) + f"?org_id={org.pk}&saved=1")
    installed = bool(con and widget_options(con))
    return render(request, "pool_service/communications/site_widget.html", {
        "form": form, "connection": con, "org": org, "configured": installed,
        "saved": request.GET.get("saved") == "1", "active_tab": "communications",
        "snippet": embed_tag(request, con) if installed else "",
    })


def _limited(con, request, operation, limit):
    # Only a configured widget allocates counters. Do not trust arbitrary proxy headers.
    client = hashlib.sha256(request.META.get("REMOTE_ADDR", "").encode()).hexdigest()[:24]
    key = f"public-widget:{con.pk}:{operation}:{client}"
    if cache.add(key, 1, timeout=60):
        return False
    try:
        return cache.incr(key) > limit
    except ValueError:
        return False


def _website_page_url(origin, path):
    """The authority comes from the verified installation, never from the payload."""
    if not isinstance(path, str) or len(path) > PAGE_URL_LIMIT or not path.startswith("/") or path.startswith("//"):
        return None
    if not path.isascii() or re.search(r"[\x00-\x20\x7f\\]", path):
        return None
    page = urlsplit(path)
    if page.fragment.startswith(("/", "!/")):
        return None
    decoded_path = unquote(page.path)
    if (decoded_path.startswith("//") or re.search(r"[\x00-\x1f\x7f\\]", decoded_path)
            or re.search(PRIVATE_PAGE_PATH, decoded_path.lower())
            or any(part in (".", "..") for part in decoded_path.split("/"))):
        return None
    query = parse_qs(page.query, keep_blank_values=True)
    routing = {}
    for name, pattern in PAGE_QUERY.items():
        if name in query:
            values = query[name]
            if len(values) != 1 or not re.fullmatch(pattern, values[0]):
                return None
            routing[name] = values[0]
    if not routing and re.search(INDEX_PAGE, page.path.lower()) and any(not re.fullmatch(TRACKING_PARAM, k) for k in query):
        return None
    public_query = urlencode(routing, safe="/")
    url = origin + page.path + ("?" + public_query if public_query else "")
    return url if len(url) <= PAGE_URL_LIMIT else None


def _send(con, session, origin, data):
    mid = data.get("message_id")
    body, name, phone = (data.get(k) for k in ("body", "name", "phone"))
    if not isinstance(mid, str) or not re.fullmatch("[0-9a-f]{32}", mid):
        raise ValueError
    if not isinstance(body, str) or not 1 <= len(body.strip()) <= 1600:
        raise ValueError
    existing = Conversation.objects.filter(connection=con, organization=con.channel.organization,
                                           external_id="chat:" + session).first()
    if existing and not name and not phone:
        name, phone = existing.participant_name, existing.provider_phone
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError
    if not isinstance(phone, str) or len(phone) > 40 or not re.fullmatch(r"[+0-9 ().-]+", phone):
        raise ValueError
    digits = re.sub(r"[ ().-]", "", phone)
    if not re.fullmatch(r"\+?[0-9]{10,15}", digits):
        raise ValueError
    if existing and normalize_phone(digits) != normalize_phone(existing.provider_phone):
        return JsonResponse({"error": "identity_changed"}, status=409)
    # The first accepted contact is evidence for this whole conversation.
    message, created = receive_message(connection=con, external_conversation_id="chat:" + session,
        participant_name=existing.participant_name if existing else name.strip(),
        participant_phone=existing.provider_phone if existing else canonical_phone_value(digits),
        body=body.strip(), external_message_id=mid, website_page_url=_website_page_url(origin, data.get("page_path")))
    if message.body != body.strip():
        return JsonResponse({"error": "message_id_conflict"}, status=409)
    return JsonResponse({"ok": True}, status=201 if created else 200)


def _operate(request, con, origin, data):
    action = data.get("action")
    if not isinstance(action, str) or action not in ("start", "send", "poll", "ack", "attachment"):
        raise ValueError
    limit = 30 if action in ("start", "send") else 300
    if _limited(con, request, action, limit):
        return JsonResponse({"error": "rate_limited"}, status=429)
    binding = [str(con.public_id), origin, con.channel.organization_id]
    if action == "start":
        token = signing.dumps([binding, secrets.token_hex(24)], salt=SESSION_SALT)
        return JsonResponse({"session": token})
    credential = data.get("session")
    try:
        if not isinstance(credential, str) or len(credential) > 1000:
            raise signing.BadSignature
        scope, key = signing.loads(credential, salt=SESSION_SALT, max_age=SESSION_AGE)
        if scope != binding or not re.fullmatch("[0-9a-f]{48}", key):
            raise signing.BadSignature
    except (signing.BadSignature, ValueError, TypeError):
        return JsonResponse({"error": "session_expired"}, status=403)
    sid = "widget-" + key
    if action == "send":
        return _send(con, sid, origin, data)
    conversation = get_object_or_404(Conversation, organization_id=con.channel.organization_id,
                                    connection=con, external_id="chat:" + sid)
    if action == "poll":
        result = communication_api.pending_website_replies(conversation)
        return JsonResponse({"messages": [{"id": m.pk, "body": m.body, "attachments": [
            {"id": a.pk, "name": a.original_name} for a in m.attachments.all()
        ]} for m in result]})
    if action == "ack":
        ids = data.get("message_ids")
        if not isinstance(ids, list) or len(ids) > 100 or any(type(i) is not int or i < 1 for i in ids):
            raise ValueError
        communication_api.ack_website_replies(conversation.messages.all(), ids)
        return JsonResponse({"ok": True})
    attachment_id = data.get("attachment_id")
    if type(attachment_id) is not int or attachment_id < 1:
        raise ValueError
    return communication_api.website_attachment_response(conversation.messages.all(), attachment_id)


@csrf_exempt
@never_cache
@require_http_methods(["GET", "POST", "OPTIONS"])
def public_widget(request, public_id):
    con = get_object_or_404(ChannelConnection.objects.select_related("channel__organization"),
        public_id=public_id, is_active=True, channel__is_active=True, channel__kind=CommunicationChannel.KIND_WEBSITE)
    options = widget_options(con)
    origin = request.headers.get("Origin")
    if not origin and request.headers.get("Sec-Fetch-Site") == "same-origin":
        origin = request.build_absolute_uri("/").rstrip("/")
    if not origin or not options.get("enabled") or origin != options.get("origin"):
        return JsonResponse({"error": "unavailable"}, status=403)
    if request.method == "OPTIONS":
        response = HttpResponse(status=204)
        response["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response["Access-Control-Allow-Headers"] = "Content-Type"
        response["Access-Control-Max-Age"] = "300"
    elif request.method == "GET":
        response = JsonResponse({"html": render_to_string("pool_service/communications/_public_widget.html", options),
                                 "page_context": PAGE_CONTEXT})
    elif request.content_type != "application/json":
        response = JsonResponse({"error": "invalid_content_type"}, status=415)
    else:
        try:
            data = communication_api._payload(request)
            # A settings edit/disable and an active visitor request must use one current binding.
            with transaction.atomic():
                con = ChannelConnection.objects.select_for_update().select_related("channel__organization").get(pk=con.pk)
                current = widget_options(con)
                if (not con.is_active or not con.channel.is_active or con.channel.kind != CommunicationChannel.KIND_WEBSITE
                        or not current.get("enabled") or current.get("origin") != origin):
                    return JsonResponse({"error": "unavailable"}, status=403)
                response = _operate(request, con, origin, data)
        except ValueError:
            response = JsonResponse({"error": "invalid_request"}, status=400)
    response["Access-Control-Allow-Origin"] = origin
    patch_vary_headers(response, ["Origin"])
    return response
