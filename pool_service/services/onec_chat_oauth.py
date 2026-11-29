"""OAuth step-up for one exact chat; never transfer the original OAuth grant."""
import uuid

from django.core import signing
from django.db import transaction
from django.utils import timezone

from pool_service.operations_mcp_auth import ONEC_DRAFTS, OperationsMcpOAuthError
from . import onec_chat_identity as identity
from .onec_draft_requests import DraftUnavailable
from .onec_write_connection import WriteError

SCOPE_PREFIX = "service2.onec.chat:"
MAX_CONTEXT_SCOPES = 32


def scope_for(row):
    return SCOPE_PREFIX + identity.confirmation_token(row)


def valid_scope_syntax(value):
    if not isinstance(value, str) or not value.startswith(SCOPE_PREFIX) or len(value) > 200:
        return False
    try:
        parts = signing.Signer(salt=identity.SALT).unsign(value[len(SCOPE_PREFIX):]).split(":")
        return len(parts) == 2 and all(str(uuid.UUID(part)) == part for part in parts)
    except (signing.BadSignature, ValueError):
        return False


def _row(scope):
    return identity.from_token(scope[len(SCOPE_PREFIX):])


def _pending(row, client_id, organization_id):
    return bool(identity.enabled() and row.grant.client_id == client_id
        and row.organization_id == organization_id and not row.revoked_at
        and not row.confirmed_at and row.challenge_expires_at > timezone.now()
        and identity._valid_grant(row))


def select_pending(authorization):
    """Clients may union old scopes. Only one fresh pending scope is issued."""
    scopes = [s for s in authorization["scopes"] if s.startswith(SCOPE_PREFIX)]
    if not scopes:
        return
    pending = []
    for scope in scopes:
        try:
            row = _row(scope)
        except DraftUnavailable:
            continue  # A previous nonce can have expired or been rotated.
        if _pending(row, authorization["client"].pk, authorization["organization_id"]):
            pending.append((scope, row))
    if len(pending) != 1:
        raise OperationsMcpOAuthError("invalid_scope", "Нужно одно действующее подтверждение чата.")
    scope, row = pending[0]
    authorization["chat_scope"] = scope
    authorization["chat_identity"] = row
    authorization["scopes"] = sorted(
        [s for s in authorization["scopes"] if not s.startswith(SCOPE_PREFIX)] + [scope]
    )


def approve(authorization, user, issue_new_code):
    """Confirm and create a separate grant atomically, with the common lock order."""
    try:
        with transaction.atomic():
            identity._lock_organization()
            row = _row(authorization["chat_scope"])
            row.grant = type(row.grant).objects.select_for_update().select_related(
                "client__principal", "principal", "authorized_by").get(pk=row.grant_id)
            identity.drafts._lock_staff(user.pk, row.organization_id)
            row = type(row).objects.select_for_update().select_related(
                "grant__client__principal", "grant__authorized_by").get(pk=row.pk)
            if not _pending(row, authorization["client"].pk, authorization["organization_id"]):
                raise DraftUnavailable
            identity.confirm(identity.confirmation_token(row), user)
            return issue_new_code()
    except (DraftUnavailable, WriteError) as exc:
        raise OperationsMcpOAuthError("access_denied", "Подтверждение чата недоступно.", status=403) from exc


def bridged_identity(current):
    """An issued scope authorizes only its exact identity and confirming user."""
    scopes = set(current.token.scopes) & set(current.grant.scopes)
    scopes = [s for s in scopes if s.startswith(SCOPE_PREFIX)]
    if len(scopes) != 1 or not valid_scope_syntax(scopes[0]):
        return None
    try:
        row = _row(scopes[0])
    except DraftUnavailable:
        return None
    row.grant = type(row.grant).objects.select_for_update().select_related(
        "client__principal", "principal", "authorized_by").get(pk=row.grant_id)
    if (row.grant_id == current.grant.pk or row.grant.client_id != current.grant.client_id
            or row.organization_id != identity.drafts.target_organization()
            or not row.confirmed_at or row.revoked_at
            or row.user_id != current.grant.authorized_by_id or not identity._valid_grant(row)):
        return None
    return row
