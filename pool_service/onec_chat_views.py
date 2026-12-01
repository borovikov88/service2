"""Small identity-only page and ChatGPT component; no pending business action runs here."""
from urllib.parse import urlencode, urlsplit, urlunsplit

from django.contrib.auth.views import redirect_to_login
from django.core import signing
from django.http import Http404
from django.shortcuts import render, redirect
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from pool_service.services import onec_chat_identity as identity
from pool_service.operations_mcp_auth import issuer_url
from pool_service.services.onec_draft_requests import DraftUnavailable, is_staff_member
from pool_service.services.onec_write_connection import WriteError

LEGACY_WIDGET_URI = "ui://rovik/onec-chat-identity-v1.html"
PREVIOUS_WIDGET_URI = "ui://rovik/onec-chat-identity-v2.html"
WIDGET_URI = "ui://rovik/onec-chat-identity-v3.html"


def confirmation_origin():
    """Reuse the browser session on the shared OAuth login host."""
    issuer = urlsplit(issuer_url())
    return urlunsplit((issuer.scheme, issuer.netloc, "", "", ""))


def confirmation_url(token):
    return confirmation_origin() + reverse("onec_chat_confirm", kwargs={"token": token})


def return_url(value):
    if (not isinstance(value, str) or len(value) > 4096 or value.strip() != value
            or "\\" in value or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        return ""
    try:
        url = urlsplit(value)
        if (url.scheme == "https" and url.hostname == "chatgpt.com" and url.port in (None, 443)
                and url.username is None and url.password is None):
            return value
    except ValueError:
        pass
    return ""


@never_cache
@csrf_protect
@require_http_methods(["GET", "POST"])
def confirm_identity(request, token):
    if not identity.enabled():
        raise Http404
    try:
        row = identity.from_token(token)
        if row.revoked_at or not identity._valid_grant(row):
            raise DraftUnavailable
    except DraftUnavailable:
        raise Http404 from None
    if request.method == "GET" and request.get_host().lower() != urlsplit(confirmation_origin()).netloc:
        # Old buttons may still point at the MCP resource host. Keep only the
        # validated host callback when moving them to the existing login session.
        destination = confirmation_url(token)
        callback = return_url(request.GET.get("redirectUrl"))
        if callback:
            destination += "?" + urlencode({"redirectUrl": callback})
        response = redirect(destination)
        response["Referrer-Policy"] = "no-referrer"
        return response
    key = "onec-chat-return:" + salted_hmac("onec-return", token).hexdigest()
    if request.method == "GET":
        destination = return_url(request.GET.get("redirectUrl"))
        if destination:
            request.session[key] = destination
    if not request.user.is_authenticated:
        return redirect_to_login(reverse("onec_chat_confirm", kwargs={"token": token}), login_url=reverse("login"))
    if not is_staff_member(request.user.pk, row.organization_id):
        raise Http404
    message, done = "", bool(row.confirmed_at and row.user_id == request.user.pk)
    if row.confirmed_at and not done:
        raise Http404
    display_name = request.user.get_full_name() or request.user.get_username()
    try:
        _author, author_name = identity.mapped_author(request.user.pk, row.organization_id)
        display_name = author_name or display_name
        if done:
            identity.validate_author_binding(row, _author)
        if request.method == "POST":
            expected = signing.loads(request.POST.get("account_binding", ""), salt=identity.SALT + "-account", max_age=600)
            if expected != [str(row.pk), str(row.challenge_nonce), request.user.pk]:
                raise DraftUnavailable
            confirmed = identity.confirm(token, request.user)
            identity.validate_author_binding(confirmed, _author)
            done = True
    except (WriteError, signing.BadSignature, DraftUnavailable) as exc:
        done = False
        message = str(exc) if isinstance(exc, WriteError) else "Подтверждение устарело. Откройте ссылку заново из чата."
    if done and not message:
        # The host supplies its own conversation callback through openExternal.
        # Also resume a previously confirmed chat without requesting consent twice.
        destination = return_url(request.session.pop(key, ""))
        if destination:
            response = redirect(destination)
            response["Referrer-Policy"] = "no-referrer"
            return response
    response = render(request, "onec_drafts/confirm_identity.html", {
        "display_name": display_name, "done": done, "message": message,
        "account_binding": signing.dumps([str(row.pk), str(row.challenge_nonce), request.user.pk], salt=identity.SALT + "-account"),
    })
    # HTTPS form posts without Origin still need a same-origin Referer for
    # Django's CSRF check. Never send the signed path to external origins.
    response["Referrer-Policy"] = "same-origin"
    response["X-Frame-Options"] = "DENY"
    return response
