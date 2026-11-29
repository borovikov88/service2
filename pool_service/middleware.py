from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from .models import OrganizationAccess, Profile
from .seo import is_indexable_host
from .security import (
    SESSION_LAST_ACTIVITY_KEY,
    SESSION_LOCKED_KEY,
    has_security_pin,
    idle_timeout_seconds,
    lock_session,
    timestamp_now,
    unlock_url,
)
from .services.finance import automatic_lock_is_disabled
from .services.permissions import organization_accesses_for_user


class TimezoneMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            try:
                profile = request.user.profile
            except Profile.DoesNotExist:
                profile = Profile.objects.create(user=request.user, timezone="Europe/Moscow")
            try:
                timezone.activate(ZoneInfo(profile.timezone or "Europe/Moscow"))
            except ZoneInfoNotFoundError:
                timezone.activate(ZoneInfo("Europe/Moscow"))
        else:
            timezone.deactivate()
        return self.get_response(request)


class AuthRedirectMiddleware:
    """
    Redirect unauthenticated users to login page except for allowed paths.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        allowed_prefixes = [
            "/accounts/login/",
            "/accounts/logout/",
            "/accounts/password-reset/",
            "/accounts/reset/",
            "/accounts/confirm-email/",
            "/accounts/confirm-phone/",
            "/oauth/finance/",
            "/oauth/1c/",
            "/oauth/operations/",
            "/invite/",
            "/client-invite/",
            "/register/",
            "/signup/personal/",
            "/signup/company/",
            "/api/smsru/",
            "/api/communications/website/",
            "/api/communications/site-callback/",
            "/api/communications/avito/",
            "/api/communications/megafon/",
            "/api/communications/max/",
            "/static/",
            "/health/",
            "/consent/",
            "/sw.js",
            "/manifest.webmanifest",
            "/robots.txt",
            "/sitemap.xml",
        ]
        if not request.user.is_authenticated:
            path = request.path
            if path in {
                "/crm/workspace/data/", "/crm/workspace/clients/", "/crm/workspace/commands/", "/crm/workspace/objects/",
            } or path.startswith("/crm/workspace/deals/") or (
                path.startswith("/crm/workspace/leads/") and path != "/crm/workspace/leads/"
            ):
                response = JsonResponse({
                    "error": "Войдите в сервис, затем повторите действие.", "code": "auth_required",
                }, status=401)
                response["Cache-Control"] = "private, no-store"
                return response
            if path.startswith("/onec/drafts/") and not path.startswith("/onec/drafts/identity/"):
                return redirect_to_login(path, login_url=reverse("login"))
            exact_allowed_paths = {
                "/",
                "/index/",
                "/mcp/test/",
                "/mcp/finance",
                "/mcp/1c",
                "/mcp/1c-drafts",
                "/mcp/operations",
                "/mcp/avito",
                "/.well-known/oauth-protected-resource/mcp/finance",
                "/.well-known/oauth-protected-resource/mcp/1c",
                "/.well-known/oauth-protected-resource/mcp/1c-drafts",
                "/.well-known/oauth-protected-resource/mcp/operations",
                "/.well-known/oauth-protected-resource/mcp/avito",
                "/.well-known/oauth-authorization-server",
                "/.well-known/oauth-authorization-server/onec-diagnostic",
                "/.well-known/oauth-authorization-server/operations",
            }
            if (path not in exact_allowed_paths and not path.startswith("/onec/drafts/identity/")
                    and not any(path.startswith(p) for p in allowed_prefixes)):
                return redirect("/accounts/login/")
        return self.get_response(request)


class SessionSecurityMiddleware:
    allowed_prefixes = (
        "/accounts/logout/",
        "/security/unlock/",
        "/security/lock/",
        "/security/passkeys/authenticate/",
        "/static/",
        "/manifest.webmanifest",
        "/sw.js",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if not user.is_authenticated:
            return self.get_response(request)

        path = request.path
        if any(path.startswith(prefix) for prefix in self.allowed_prefixes):
            return self.get_response(request)

        has_passkey = user.webauthn_credentials.exists()
        user._has_passkey_cache = has_passkey
        if not has_security_pin(user) and not has_passkey:
            request.session[SESSION_LOCKED_KEY] = False
            request.session[SESSION_LAST_ACTIVITY_KEY] = timestamp_now()
            return self.get_response(request)

        now_ts = timestamp_now()
        last_activity = int(request.session.get(SESSION_LAST_ACTIVITY_KEY) or now_ts)
        locked = bool(request.session.get(SESSION_LOCKED_KEY))
        if (
            not locked
            and not automatic_lock_is_disabled(user)
            and now_ts - last_activity >= idle_timeout_seconds()
        ):
            lock_session(request, next_url=request.get_full_path())
            locked = True

        if locked:
            if request.headers.get("x-requested-with") == "XMLHttpRequest" or path.startswith("/api/"):
                return JsonResponse({"locked": True, "unlock_url": unlock_url(request.get_full_path())}, status=423)
            return redirect(unlock_url(request.get_full_path()))

        request.session[SESSION_LAST_ACTIVITY_KEY] = now_ts
        request.session.modified = True
        return self.get_response(request)


class FinanceOnlyRoleMiddleware:
    operational_roles = {"owner", "admin", "manager", "service", "installer"}
    allowed_prefixes = (
        "/accounts/",
        "/oauth/finance/",
        "/oauth/1c/",
        "/oauth/operations/",
        "/mcp/",
        "/.well-known/",
        "/api/push/",
        "/billing/",
        "/consent/",
        "/finance/",
        "/onec/drafts/",
        "/media/",
        "/notifications/",
        "/profile/",
        "/security/",
        "/static/",
        "/manifest.webmanifest",
        "/sw.js",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if user.is_authenticated and not user.is_superuser:
            accesses = organization_accesses_for_user(user)
            roles = {access.role for access in accesses}
            finance_only = "accountant" in roles and not bool(roles & self.operational_roles)
            if finance_only and request.path.startswith("/pools/"):
                if request.path.endswith("/service-details/"):
                    return self.get_response(request)
                if request.path.endswith("/edit/"):
                    return self.get_response(request)
                if request.method in {"GET", "HEAD", "OPTIONS"}:
                    return self.get_response(request)
                return HttpResponseForbidden()
            if finance_only and not any(request.path.startswith(prefix) for prefix in self.allowed_prefixes):
                if request.method not in {"GET", "HEAD", "OPTIONS"}:
                    return HttpResponseForbidden()
                return redirect(reverse("finance_dashboard"))
        return self.get_response(request)


class RobotsTagMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        host = request.get_host().split(":", 1)[0].lower()
        if not is_indexable_host(host):
            response["X-Robots-Tag"] = "noindex, nofollow"
        return response
