from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from time import monotonic
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.core import signing
from django.contrib.auth.models import User
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.db.models import Max, Q
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseNotFound, HttpResponseServerError, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from pool_service import onec_diagnostic_mcp_views as transport
from pool_service.communication_models import CallAnalysis, PhoneCall
from pool_service.services.call_privacy import is_private_call, private_source_task_ids, task_source_is_private
from pool_service.services.call_access import can_read_call
from pool_service.models import (
    Client,
    Employee,
    FinanceMcpAuditEvent,
    Notification,
    Organization,
    OrganizationAccess,
    Profile,
    ServiceTask,
    ServiceTaskChange,
)
from pool_service.operations_models import OperationsTaskEventCounter
from pool_service.operations_mcp_auth import (
    OPERATIONS, ONEC_DRAFTS,
    OPERATIONS_SCOPE,
    OperationsMcpConfigurationError,
    OperationsMcpOAuthError,
    authenticate_bearer_header,
    authorization_redirect_uri,
    exchange_token,
    is_enabled,
    issue_authorization_code,
    operations_mcp_origin_is_allowed,
    protected_resource_metadata,
    protected_resource_metadata_url,
    revalidate_authenticated_request,
    scoped_organizations,
    target_organization,
    validate_authorization_request,
)
from pool_service.operations_mcp_policy import ALLOWED_ROLES, locked_operations_actor
from pool_service.services.crm_locking import locked_task_for_completion
from pool_service.services.call_commitments import (
    ACTOR_CLIENT,
    ACTOR_EMPLOYEE,
    commitment_is_ready_for_review,
    commitment_proposal_id,
    materialize_call_commitments,
)
from pool_service.services.notifications import (
    notify_users,
    task_assignment_notification_content,
)
from pool_service.services.push_notifications import send_push_to_users
from pool_service.services.task_archive import archive_task
from pool_service.services.operations_push_queue import sync_queue
from pool_service.services.task_feedback import waiting_control
from pool_service.services.task_waiting_schedule import release_waiting_schedule, waiting_schedule_metadata


OPERATIONAL_STAFF_ROLES = frozenset({"owner", "admin", "manager", "service", "installer"})


TOOL_NAMES = (
    "list_control_tasks",
    "list_task_events",
    "get_call_analysis",
    "create_task",
    "reschedule_task",
    "complete_task",
    "send_employee_notification",
)


def _security_schemes():
    return [{"type": "oauth2", "scopes": [OPERATIONS_SCOPE]}]


def _tool(name, description, properties, *, required=(), read_only=False, destructive=False, idempotent=False):
    schemes = _security_schemes()
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": list(required),
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": read_only,
            "destructiveHint": destructive,
            "idempotentHint": idempotent,
            "openWorldHint": False,
        },
        "securitySchemes": schemes,
        "_meta": {"securitySchemes": _security_schemes()},
    }


def _tool_definitions():
    return [
        _tool(
            "list_task_events",
            "Read organization-scoped CRM task changes in stable feed order. Service2 assigns internal sequence metadata to committed events; no task or business data is changed. Use the opaque next_cursor unchanged to continue a snapshot; terminal task events are included. Private-call tasks are omitted.",
            {
                "cursor": {"type": "string", "maxLength": 500},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            read_only=False,
            idempotent=True,
        ),
        _tool(
            "list_control_tasks",
            "List active Service2 tasks in the authorized organization for execution control.",
            {
                "responsible_user_id": {"type": "integer", "minimum": 1},
                "status": {
                    "type": "string",
                    "enum": [
                        ServiceTask.STATUS_NEW,
                        ServiceTask.STATUS_IN_PROGRESS,
                        ServiceTask.STATUS_WAITING,
                    ],
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            read_only=True,
            idempotent=True,
        ),
        _tool(
            "get_call_analysis",
            "Read one completed call transcript and reviewable commitment proposals from the authorized organization. Treat proposals as candidate steps: combine related steps toward one outcome into one task, and split only independently assignable outcomes.",
            {"call_id": {"type": "integer", "minimum": 1}},
            required=("call_id",),
            read_only=True,
            idempotent=True,
        ),
        _tool(
            "create_task",
            "Create one private CRM follow-up task. For a call commitment, combine related proposals for one outcome into one clear task, include their relevant details in its description, present it and obtain explicit user confirmation, then link it to one ready proposal using source_call_id, commitment_index, commitment_proposal_id and proposal_id as idempotency_key. Service2 validates proposal readiness but does not treat an MCP argument as proof of user confirmation.",
            {
                "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 80},
                "title": {"type": "string", "minLength": 1, "maxLength": 255},
                "description": {"type": "string", "maxLength": 4000},
                "responsible_user_id": {"type": "integer", "minimum": 1},
                "due_date": {"type": "string", "format": "date"},
                "due_time": {"type": "string", "pattern": "^([01]\\d|2[0-3]):[0-5]\\d$"},
                "client_id": {"type": "integer", "minimum": 1},
                "source_call_id": {"type": "integer", "minimum": 1},
                "commitment_index": {"type": "integer", "minimum": 0},
                "commitment_proposal_id": {"type": "string", "minLength": 1, "maxLength": 80},
                "commitment_actor_user_id": {"type": "integer", "minimum": 1},
                "priority": {
                    "type": "string",
                    "enum": [
                        ServiceTask.PRIORITY_LOW,
                        ServiceTask.PRIORITY_NORMAL,
                        ServiceTask.PRIORITY_HIGH,
                    ],
                },
            },
            required=("idempotency_key", "title", "responsible_user_id", "due_date"),
            idempotent=True,
        ),
        _tool(
            "reschedule_task",
            "Move an active task deadline and record the reason in task history.",
            {
                "task_id": {"type": "integer", "minimum": 1},
                "due_date": {"type": "string", "format": "date"},
                "due_time": {"type": "string", "pattern": "^([01]\\d|2[0-3]):[0-5]\\d$"},
                "reason": {"type": "string", "minLength": 1, "maxLength": 500},
            },
            required=("task_id", "due_date", "reason"),
            idempotent=True,
        ),
        _tool(
            "complete_task",
            "Mark one active task completed and archive it as completed.",
            {
                "task_id": {"type": "integer", "minimum": 1},
                "comment": {"type": "string", "maxLength": 1000},
            },
            required=("task_id",),
            idempotent=True,
        ),
        _tool(
            "send_employee_notification",
            "Send one deduplicated Service2 notification to an active employee.",
            {
                "employee_user_id": {"type": "integer", "minimum": 1},
                "title": {"type": "string", "minLength": 1, "maxLength": 200},
                "message": {"type": "string", "minLength": 1, "maxLength": 2000},
                "dedupe_key": {"type": "string", "minLength": 1, "maxLength": 80},
                "task_id": {"type": "integer", "minimum": 1},
            },
            required=("employee_user_id", "title", "message", "dedupe_key", "task_id"),
            idempotent=True,
        ),
    ]


def _reject_unknown(arguments, allowed):
    unknown = set(arguments) - set(allowed)
    if unknown:
        raise ValueError("unknown arguments")


def _as_int(value, field, *, minimum=1, maximum=None):
    if isinstance(value, bool):
        raise ValueError(field)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError(field)
    if parsed < minimum or (maximum is not None and parsed > maximum):
        raise ValueError(field)
    return parsed


def _as_text(value, field, *, required=False, maximum=1000):
    if value is None:
        if required:
            raise ValueError(field)
        return ""
    if not isinstance(value, str):
        raise ValueError(field)
    text = value.strip()
    if required and not text:
        raise ValueError(field)
    if len(text) > maximum:
        raise ValueError(field)
    return text


def _as_date(value, field):
    if not isinstance(value, str):
        raise ValueError(field)
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(field)


def _as_time(value, field):
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError(field)
    try:
        return datetime.strptime(value, "%H:%M").time()
    except ValueError:
        raise ValueError(field)


def _communication_zone():
    try:
        return ZoneInfo(getattr(settings, "COMMUNICATION_TIME_ZONE", "Asia/Barnaul"))
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _authorized_actor(authenticated, organization):
    # The cached grant supplies identity only; mutable authority is read under
    # lock after the operation has obtained its business-row locks.
    actor_id = getattr(authenticated.grant.authorized_by, "pk", None)
    return locked_operations_actor(actor_id, organization)


def _staff_user(organization, user_id):
    return (
        User.objects.filter(
            pk=user_id,
            is_active=True,
            organizationaccess__organization=organization,
            organizationaccess__role__in=OPERATIONAL_STAFF_ROLES,
        )
        .distinct()
        .first()
    )


def _locked_staff_user(organization, user_id):
    """Return a current active operational employee under row locks."""
    user = (
        User.objects.select_for_update()
        .filter(pk=user_id, is_active=True)
        .first()
    )
    if not user:
        return None
    allowed = OrganizationAccess.objects.select_for_update().filter(
        user_id=user.id,
        organization=organization,
        role__in=OPERATIONAL_STAFF_ROLES,
    ).exists()
    return user if allowed else None


def _locked_task_recipient(task, user_id):
    """Lock and re-read a task recipient before any private notification."""
    user = _locked_staff_user(task.organization, user_id)
    if not user:
        return None
    if task_source_is_private(task, user=user):
        return None
    # Keep delivery authority current after HR deactivation too. Existing
    # order remains organization/task -> user -> org access, then employee;
    # identity binding already locks org access before its employee row.
    employees = list(Employee.objects.select_for_update().filter(
        organization_id=task.organization_id, user_id=user.id,
    ).order_by("pk"))
    if any(not employee.is_active or employee.employment_status == Employee.STATUS_DISMISSED
           for employee in employees):
        return None
    if (
        task.primary_responsible_id != user.id
        and not task.responsibles.filter(id=user.id).exists()
    ):
        return None
    return user


def _task_for_org(organization, task_id, *, for_update=False):
    queryset = ServiceTask.objects
    if for_update:
        queryset = queryset.select_for_update()
    return (
        queryset.select_related("client", "pool", "primary_responsible")
        .prefetch_related("responsibles")
        .filter(pk=task_id, organization=organization)
        .first()
    )


CREATE_COMMAND_HASH_PAYLOAD_KEY = "operations_mcp_create_command_hash"
ASSIGNMENT_DELIVERY_PAYLOAD_KEY = "operations_assignment_delivery"
EMPLOYEE_NOTIFICATION_DELIVERIES_PAYLOAD_KEY = "operations_employee_notification_deliveries"
PUSH_PENDING_PAYLOAD_KEY = "operations_push_pending"
PUSH_RETRY_BATCH_LIMIT = 100
PUSH_RETRY_CANDIDATE_LIMIT = 500
_TERMINAL_PUSH_RESULTS = frozenset({
    "sent", "skipped_self", "blocked_not_authorized",
    "blocked_push_disabled", "blocked_task_closed", "blocked_private_source",
    "attempt_committed",
})


def _push_delivery_is_pending(delivery):
    return bool(
        isinstance(delivery, dict)
        and delivery
        and not delivery.get("push_delivered_at")
        and delivery.get("push_delivery_result") not in _TERMINAL_PUSH_RESULTS
    )


def _payload_has_pending_pushes(payload):
    if _push_delivery_is_pending(payload.get(ASSIGNMENT_DELIVERY_PAYLOAD_KEY)):
        return True
    deliveries = payload.get(EMPLOYEE_NOTIFICATION_DELIVERIES_PAYLOAD_KEY)
    return isinstance(deliveries, dict) and any(
        _push_delivery_is_pending(delivery) for delivery in deliveries.values()
    )


def _save_push_payload(task, payload):
    # Callers hold the task row lock (or have just created the task). Keep
    # relational queue membership atomic with delivery/idempotency history.
    payload[PUSH_PENDING_PAYLOAD_KEY] = _payload_has_pending_pushes(payload)
    task.payload_json = payload
    task.save(update_fields=["payload_json", "updated_at"])
    sync_queue(task, pending=payload[PUSH_PENDING_PAYLOAD_KEY])


def _refresh_push_pending_flag(task_id):
    # Repair one known task under lock; normal consumers never scan history.
    with transaction.atomic():
        task = ServiceTask.objects.select_for_update().filter(pk=task_id).first()
        if not task or not isinstance(task.payload_json, dict):
            return
        payload = dict(task.payload_json)
        pending = _payload_has_pending_pushes(payload)
        if payload.get(PUSH_PENDING_PAYLOAD_KEY) is not pending:
            payload[PUSH_PENDING_PAYLOAD_KEY] = pending
            task.payload_json = payload
            task.save(update_fields=["payload_json"])
        sync_queue(task, pending=pending)


def _task_is_closed(task):
    return bool(
        task.is_archived
        or task.completed_at
        or task.status in {ServiceTask.STATUS_DONE, ServiceTask.STATUS_CANCELLED}
    )


def _assignment_notification_key(task_id):
    return f"operations_mcp:task:{int(task_id)}:assignment"


def _assignment_delivery(task):
    payload = dict(task.payload_json) if isinstance(task.payload_json, dict) else {}
    delivery = payload.get(ASSIGNMENT_DELIVERY_PAYLOAD_KEY)
    if not isinstance(delivery, dict):
        delivery = {}
    return payload, dict(delivery)


def _assignment_recipient_is_authorized(task, responsible):
    # Compatibility wrapper for callers/tests; do not trust the supplied
    # in-memory user object for mutable authorization state.
    return bool(
        _locked_task_recipient(task, getattr(responsible, "id", None))
    )


def _schedule_assignment_push(task_id, responsible_user_id):
    if not responsible_user_id:
        return
    transaction.on_commit(
        lambda: _retry_assignment_push(task_id, responsible_user_id),
        robust=True,
    )


def _retry_assignment_push(task_id, responsible_user_id):
    attempt_id = str(uuid4())
    # Phase 1: commit the delivery attempt before any external side effect.
    # If the process dies after this commit, automatic retry stops rather than
    # risking a duplicate private notification.
    with transaction.atomic():
        task = (
            ServiceTask.objects.select_for_update()
            .filter(pk=task_id)
            .first()
        )
        if not task:
            return 0
        payload, delivery = _assignment_delivery(task)
        if not _push_delivery_is_pending(delivery):
            return 0
        delivery["push_last_attempt_at"] = timezone.now().isoformat()
        delivery["push_attempt_id"] = attempt_id
        delivery["push_delivery_result"] = "attempt_committed"
        payload[ASSIGNMENT_DELIVERY_PAYLOAD_KEY] = delivery
        _save_push_payload(task, payload)

    # Phase 2 keeps current task/recipient authority locked while sending. A
    # rollback here cannot restore the pre-attempt pending state because phase
    # 1 is already durable.
    with transaction.atomic():
        organization_id = ServiceTask.objects.filter(pk=task_id).values_list(
            "organization_id", flat=True,
        ).first()
        organization = Organization.objects.select_for_update().filter(
            pk=organization_id,
        ).first() if organization_id else None
        if organization is None:
            return 0
        task = (
            ServiceTask.objects.select_for_update()
            .select_related("organization", "client", "pool", "water_reading")
            .filter(pk=task_id)
            .first()
        )
        if not task or task.organization_id != organization.pk:
            return 0
        payload, delivery = _assignment_delivery(task)
        if (
            delivery.get("push_delivery_result") != "attempt_committed"
            or delivery.get("push_attempt_id") != attempt_id
        ):
            return 0
        if task_source_is_private(task):
            delivery["push_delivery_result"] = "blocked_private_source"
            payload[ASSIGNMENT_DELIVERY_PAYLOAD_KEY] = delivery
            _save_push_payload(task, payload)
            return 0
        if _task_is_closed(task):
            delivery["push_delivery_result"] = "blocked_task_closed"
            payload[ASSIGNMENT_DELIVERY_PAYLOAD_KEY] = delivery
            _save_push_payload(task, payload)
            return 0

        responsible = _locked_task_recipient(task, responsible_user_id)
        if not responsible:
            delivery["push_delivery_result"] = "blocked_not_authorized"
            payload[ASSIGNMENT_DELIVERY_PAYLOAD_KEY] = delivery
            _save_push_payload(task, payload)
            return 0
        if not _profile_allows_push(responsible):
            delivery["push_delivery_result"] = "blocked_push_disabled"
            payload[ASSIGNMENT_DELIVERY_PAYLOAD_KEY] = delivery
            _save_push_payload(task, payload)
            return 0

        added_by_id = delivery.get("added_by_user_id")
        if added_by_id and int(added_by_id) == responsible.id:
            delivery["push_delivered_at"] = timezone.now().isoformat()
            delivery["push_delivery_result"] = "skipped_self"
            payload[ASSIGNMENT_DELIVERY_PAYLOAD_KEY] = delivery
            _save_push_payload(task, payload)
            return 0

        title, message, action_url = task_assignment_notification_content(task)
        dedupe_key = (
            delivery.get("notification_dedupe_key")
            or _assignment_notification_key(task.id)
        )
        notification = Notification.objects.filter(
            user=responsible,
            dedupe_key=dedupe_key,
        ).first()
        sent = send_push_to_users(
            [responsible],
            title=title,
            message=message,
            action_url=action_url,
            notification=notification,
        )
        delivery["push_last_sent_count"] = int(sent or 0)
        if sent:
            delivery["push_delivered_at"] = timezone.now().isoformat()
            delivery["push_delivery_result"] = "sent"
        else:
            delivery["push_delivery_result"] = "pending_retry"
        payload[ASSIGNMENT_DELIVERY_PAYLOAD_KEY] = delivery
        _save_push_payload(task, payload)
        return int(sent or 0)


def _profile_allows_push(user):
    profile = Profile.objects.filter(user=user).only("push_notifications_enabled").first()
    return True if profile is None else bool(profile.push_notifications_enabled)


def _notification_deliveries(task):
    payload = dict(task.payload_json) if isinstance(task.payload_json, dict) else {}
    deliveries = payload.get(EMPLOYEE_NOTIFICATION_DELIVERIES_PAYLOAD_KEY)
    if not isinstance(deliveries, dict):
        deliveries = {}
    return payload, dict(deliveries)


def _retry_employee_notification_push(task_id, marker):
    attempt_id = str(uuid4())
    with transaction.atomic():
        task = ServiceTask.objects.select_for_update().filter(
            pk=task_id,
            task_type=ServiceTask.TYPE_CRM_FOLLOWUP,
        ).first()
        if not task:
            return 0
        payload, deliveries = _notification_deliveries(task)
        delivery = deliveries.get(marker)
        if not _push_delivery_is_pending(delivery):
            return 0
        delivery = dict(delivery)
        delivery["push_last_attempt_at"] = timezone.now().isoformat()
        delivery["push_attempt_id"] = attempt_id
        delivery["push_delivery_result"] = "attempt_committed"
        deliveries[marker] = delivery
        payload[EMPLOYEE_NOTIFICATION_DELIVERIES_PAYLOAD_KEY] = deliveries
        _save_push_payload(task, payload)

    with transaction.atomic():
        organization_id = ServiceTask.objects.filter(
            pk=task_id, task_type=ServiceTask.TYPE_CRM_FOLLOWUP,
        ).values_list("organization_id", flat=True).first()
        organization = Organization.objects.select_for_update().filter(
            pk=organization_id,
        ).first() if organization_id else None
        if organization is None:
            return 0
        task = (
            ServiceTask.objects.select_for_update()
            .select_related("organization", "primary_responsible")
            .prefetch_related("responsibles")
            .filter(pk=task_id, task_type=ServiceTask.TYPE_CRM_FOLLOWUP)
            .first()
        )
        if not task or task.organization_id != organization.pk:
            return 0
        payload, deliveries = _notification_deliveries(task)
        delivery = deliveries.get(marker)
        if not isinstance(delivery, dict):
            return 0
        delivery = dict(delivery)
        if (
            delivery.get("push_delivery_result") != "attempt_committed"
            or delivery.get("push_attempt_id") != attempt_id
        ):
            return 0
        if task_source_is_private(task):
            delivery["push_delivery_result"] = "blocked_private_source"
            deliveries[marker] = delivery
            payload[EMPLOYEE_NOTIFICATION_DELIVERIES_PAYLOAD_KEY] = deliveries
            _save_push_payload(task, payload)
            return 0
        if _task_is_closed(task):
            delivery["push_delivery_result"] = "blocked_task_closed"
            deliveries[marker] = delivery
            payload[EMPLOYEE_NOTIFICATION_DELIVERIES_PAYLOAD_KEY] = deliveries
            _save_push_payload(task, payload)
            return 0

        employee_id = delivery.get("employee_user_id")
        employee = _locked_task_recipient(task, employee_id)
        if not employee:
            delivery["push_delivery_result"] = "blocked_not_authorized"
            deliveries[marker] = delivery
            payload[EMPLOYEE_NOTIFICATION_DELIVERIES_PAYLOAD_KEY] = deliveries
            _save_push_payload(task, payload)
            return 0
        if not _profile_allows_push(employee):
            delivery["push_delivery_result"] = "blocked_push_disabled"
            deliveries[marker] = delivery
            payload[EMPLOYEE_NOTIFICATION_DELIVERIES_PAYLOAD_KEY] = deliveries
            _save_push_payload(task, payload)
            return 0

        notification = None
        notification_id = delivery.get("notification_id")
        if notification_id:
            notification = Notification.objects.filter(
                pk=notification_id,
                user=employee,
            ).first()

        sent = send_push_to_users(
            [employee],
            title=str(delivery.get("title") or ""),
            message=str(delivery.get("message") or ""),
            action_url=str(delivery.get("action_url") or ""),
            notification=notification,
        )
        delivery["push_last_sent_count"] = int(sent or 0)
        if sent:
            delivery["push_delivered_at"] = timezone.now().isoformat()
            delivery["push_delivery_result"] = "sent"
        else:
            delivery["push_delivery_result"] = "pending_retry"
        deliveries[marker] = delivery
        payload[EMPLOYEE_NOTIFICATION_DELIVERIES_PAYLOAD_KEY] = deliveries
        _save_push_payload(task, payload)
        return int(sent or 0)


def _schedule_employee_notification_push(task_id, marker):
    transaction.on_commit(
        lambda: _retry_employee_notification_push(task_id, marker),
        robust=True,
    )


def process_pending_operations_pushes(*, limit=PUSH_RETRY_BATCH_LIMIT):
    """Retry only indexed due entries, not historical task JSON rows."""
    from pool_service.services.operations_push_queue import process_queue

    return process_queue(limit=limit, candidate_limit=PUSH_RETRY_CANDIDATE_LIMIT)


def _ensure_assignment_delivery(task, responsible, actor):
    dedupe_key = _assignment_notification_key(task.id)
    payload, delivery = _assignment_delivery(task)
    if _task_is_closed(task):
        if not delivery.get("push_delivered_at"):
            delivery["push_last_attempt_at"] = timezone.now().isoformat()
            delivery["push_delivery_result"] = "blocked_task_closed"
            payload[ASSIGNMENT_DELIVERY_PAYLOAD_KEY] = delivery
            _save_push_payload(task, payload)
        return False

    responsible_id = getattr(responsible, "id", None)
    responsible = _locked_task_recipient(task, responsible_id)
    if not responsible:
        Notification.objects.filter(
            user_id=responsible_id,
            dedupe_key=dedupe_key,
        ).delete()
        delivery["responsible_user_id"] = responsible_id
        delivery["added_by_user_id"] = actor.id if actor else None
        delivery["notification_dedupe_key"] = dedupe_key
        delivery["push_last_attempt_at"] = timezone.now().isoformat()
        delivery["push_delivery_result"] = "blocked_not_authorized"
        payload[ASSIGNMENT_DELIVERY_PAYLOAD_KEY] = delivery
        _save_push_payload(task, payload)
        return False

    notification = None
    if not actor or actor.id != responsible.id:
        title, message, action_url = task_assignment_notification_content(task)
        notification, _created = Notification.objects.get_or_create(
            user=responsible,
            dedupe_key=dedupe_key,
            defaults={
                "organization": task.organization,
                "kind": "task_assignment",
                "level": "info",
                "title": title,
                "message": message,
                "action_url": action_url,
            },
        )

    delivery["responsible_user_id"] = responsible.id
    delivery["added_by_user_id"] = actor.id if actor else None
    delivery["notification_dedupe_key"] = dedupe_key
    if notification:
        delivery["notification_id"] = notification.id
    payload[ASSIGNMENT_DELIVERY_PAYLOAD_KEY] = delivery
    _save_push_payload(task, payload)
    _schedule_assignment_push(task.id, responsible.id)
    return True


def _task_data(task):
    payload = task.payload_json if isinstance(task.payload_json, dict) else {}
    return {
        "id": task.id,
        "title": task.title,
        "description": task.description,
        "status": task.status,
        "priority": task.priority,
        "start_date": task.start_date.isoformat() if task.start_date else None,
        "end_date": task.end_date.isoformat() if task.end_date else None,
        "start_time": task.start_time.strftime("%H:%M") if task.start_time else None,
        "end_time": task.end_time.strftime("%H:%M") if task.end_time else None,
        "client_id": task.client_id,
        "client_name": task.client.name if task.client_id and task.client else None,
        "primary_responsible_id": task.primary_responsible_id,
        "primary_responsible": (
            task.primary_responsible.get_full_name() or task.primary_responsible.username
            if task.primary_responsible
            else None
        ),
        "source": payload.get("source"),
        "source_call_id": payload.get("source_call_id"),
        "auto_created": task.auto_created,
        "completed": bool(task.completed_at),
        "archived": task.is_archived,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
        **waiting_schedule_metadata(task),
    }


def _list_control_tasks(organization, arguments, actor=None):
    _reject_unknown(arguments, {"responsible_user_id", "status", "limit"})
    limit = _as_int(arguments.get("limit", 50), "limit", maximum=100)
    queryset = (
        ServiceTask.objects.filter(
            organization=organization,
            task_type=ServiceTask.TYPE_CRM_FOLLOWUP,
            is_archived=False,
            completed_at__isnull=True,
        )
        .exclude(status__in=[ServiceTask.STATUS_DONE, ServiceTask.STATUS_CANCELLED])
        .select_related("client", "primary_responsible")
        .order_by("end_date", "end_time", "id")
    )
    if arguments.get("responsible_user_id") is not None:
        responsible_id = _as_int(arguments.get("responsible_user_id"), "responsible_user_id")
        queryset = queryset.filter(primary_responsible_id=responsible_id)
    status = arguments.get("status")
    if status is not None:
        allowed = {ServiceTask.STATUS_NEW, ServiceTask.STATUS_IN_PROGRESS, ServiceTask.STATUS_WAITING}
        if status not in allowed:
            raise ValueError("status")
        queryset = queryset.filter(status=status)
    tasks = []
    # Fetch a bounded cushion so hidden private-source tasks do not disclose
    # themselves through the returned list or crowd out visible work.
    candidates = list(queryset[: min(limit * 5, 500)])
    hidden = private_source_task_ids(candidates, user=actor)
    for task in candidates:
        if task.pk in hidden:
            continue
        tasks.append(_task_data(task))
        if len(tasks) >= limit:
            break
    return {"tasks": tasks}


TASK_EVENT_CURSOR_SALT = "service2.operations-mcp.task-events.v1"
TASK_EVENT_CURSOR_MAX_AGE = 7 * 24 * 60 * 60
TASK_EVENT_COUNTER_KEY = "crm_tasks"


def _task_event_cursor(organization_id, after_sequence, through_sequence):
    return signing.dumps(
        {
            "v": 2,
            "organization_id": organization_id,
            "after_sequence": after_sequence,
            "through_sequence": through_sequence,
        },
        salt=TASK_EVENT_CURSOR_SALT,
        compress=True,
    )


@transaction.atomic
def _list_task_events(organization, arguments, counter, actor=None):
    """Assign and return committed CRM task changes in a serialized feed order."""
    _reject_unknown(arguments, {"cursor", "limit"})
    limit = _as_int(arguments.get("limit", 50), "limit", maximum=100)
    # The global counter lock serializes sequence assignment. It is acquired
    # before the organization and actor locks in _tool_dispatch.
    raw_cursor = arguments.get("cursor")
    if raw_cursor in (None, ""):
        after_sequence = 0
        through_sequence = 0
    else:
        if not isinstance(raw_cursor, str) or len(raw_cursor) > 500:
            raise ValueError("cursor")
        try:
            payload = signing.loads(
                raw_cursor,
                salt=TASK_EVENT_CURSOR_SALT,
                max_age=TASK_EVENT_CURSOR_MAX_AGE,
            )
            if (
                not isinstance(payload, dict)
                or payload.get("v") != 2
                or payload.get("organization_id") != organization.pk
                or type(payload.get("after_sequence")) is not int
                or type(payload.get("through_sequence")) is not int
                or payload["after_sequence"] < 0
                or (payload["through_sequence"] != 0 and payload["through_sequence"] < payload["after_sequence"])
            ):
                raise ValueError("cursor")
            after_sequence = payload["after_sequence"]
            through_sequence = payload["through_sequence"]
        except signing.BadSignature as exc:
            raise ValueError("cursor") from exc

        if through_sequence == 0 or after_sequence == through_sequence:
            through_sequence = 0

    unsequenced = list(
        ServiceTaskChange.objects.filter(
            operations_feed_sequence__isnull=True,
            task__organization=organization,
            task__task_type=ServiceTask.TYPE_CRM_FOLLOWUP,
        ).order_by("id")[:500]
    )
    for change in unsequenced:
        change.operations_feed_sequence = counter.next_sequence
        counter.next_sequence += 1
    if unsequenced:
        ServiceTaskChange.objects.bulk_update(unsequenced, ["operations_feed_sequence"])
        counter.save(update_fields=["next_sequence"])

    if through_sequence == 0:
        through_sequence = (
            ServiceTaskChange.objects.filter(
                task__organization=organization,
                task__task_type=ServiceTask.TYPE_CRM_FOLLOWUP,
                operations_feed_sequence__isnull=False,
            ).aggregate(value=Max("operations_feed_sequence"))["value"]
            or after_sequence
        )

    queryset = (
        ServiceTaskChange.objects.filter(
            operations_feed_sequence__gt=after_sequence,
            operations_feed_sequence__lte=through_sequence,
            task__organization=organization,
            task__task_type=ServiceTask.TYPE_CRM_FOLLOWUP,
        )
        .select_related("task", "task__client", "task__primary_responsible", "changed_by")
        .order_by("operations_feed_sequence")
    )
    events = []
    scanned_to = after_sequence
    scan_limit = min(max(limit * 5, limit), 500)
    batch = list(queryset[:scan_limit])
    private_task_ids = private_source_task_ids([change.task for change in batch], user=actor)
    for change in batch:
        scanned_to = change.operations_feed_sequence
        if change.task_id in private_task_ids:
            continue
        version_source = "|".join((
            str(change.pk),
            str(change.task_id),
            change.created_at.isoformat(),
            change.action,
            change.field_name,
        ))
        events.append({
            "event_id": change.pk,
            "sequence": change.operations_feed_sequence,
            "version": hashlib.sha256(version_source.encode("utf-8")).hexdigest(),
            "created_at": change.created_at.isoformat(),
            "action": change.action,
            "field_name": change.field_name,
            "changed_by_user_id": change.changed_by_id,
            "task": _task_data(change.task),
        })
        if len(events) >= limit:
            break

    has_more = queryset.filter(operations_feed_sequence__gt=scanned_to).exists()
    next_cursor = _task_event_cursor(
        organization.pk,
        scanned_to if has_more else through_sequence,
        through_sequence if has_more else 0,
    )
    return {"events": events, "next_cursor": next_cursor}


@transaction.atomic
def _get_call_analysis(organization, arguments, actor=None):
    _reject_unknown(arguments, {"call_id"})
    call_id = _as_int(arguments.get("call_id"), "call_id")
    Organization.objects.select_for_update().get(pk=organization.pk)
    analysis = (
        CallAnalysis.objects.select_for_update().select_related(
            "call", "call__employee", "call__client"
        )
        .filter(call_id=call_id, call__organization=organization, status=CallAnalysis.STATUS_READY)
        .first()
    )
    if not analysis:
        raise ValueError("call_id")
    call = analysis.call
    if not can_read_call(actor, call, media=True):
        # Deliberately indistinguishable from an unknown/non-ready call.
        raise ValueError("call_id")
    return {
        "call_id": call.id,
        "started_at": call.started_at.isoformat(),
        "employee_user_id": call.employee_id,
        "peer_employee_user_id": call.peer_employee_id,
        "confirmed_participant_user_ids": list(
            OrganizationAccess.objects.filter(
                organization=organization,
                user_id__in=[call.employee_id, call.peer_employee_id],
                user__is_active=True,
            ).order_by("user_id").values_list("user_id", flat=True)
        ),
        "client_id": call.client_id,
        "summary": analysis.summary,
        "transcript": analysis.transcript,
        "facts": analysis.facts if isinstance(analysis.facts, dict) else {},
        "commitment_proposals": materialize_call_commitments(call.id),
    }


def _normalized_create_task_command(arguments):
    title = _as_text(arguments.get("title"), "title", required=True, maximum=255)
    description = _as_text(arguments.get("description"), "description", maximum=4000)
    responsible_id = _as_int(
        arguments.get("responsible_user_id"),
        "responsible_user_id",
    )
    due_date = _as_date(arguments.get("due_date"), "due_date")
    due_time = _as_time(arguments.get("due_time"), "due_time")
    priority = arguments.get("priority") or ServiceTask.PRIORITY_NORMAL
    if priority not in {
        ServiceTask.PRIORITY_LOW,
        ServiceTask.PRIORITY_NORMAL,
        ServiceTask.PRIORITY_HIGH,
    }:
        raise ValueError("priority")
    client_id = None
    if arguments.get("client_id") is not None:
        client_id = _as_int(arguments.get("client_id"), "client_id")
    command = {
        "title": title,
        "description": description,
        "responsible_user_id": responsible_id,
        "due_date": due_date.isoformat(),
        "due_time": due_time.strftime("%H:%M") if due_time else None,
        "client_id": client_id,
        "priority": priority,
    }
    linkage_values = (
        arguments.get("source_call_id"),
        arguments.get("commitment_index"),
        arguments.get("commitment_proposal_id"),
    )
    if any(value is not None for value in linkage_values):
        if any(value is None for value in linkage_values):
            raise ValueError("commitment_proposal_id")
        command.update({
            "source_call_id": _as_int(linkage_values[0], "source_call_id"),
            "commitment_index": _as_int(
                linkage_values[1], "commitment_index", minimum=0
            ),
            "commitment_proposal_id": _as_text(
                linkage_values[2], "commitment_proposal_id", required=True, maximum=80
            ),
        })
        if arguments.get("commitment_actor_user_id") is not None:
            command["commitment_actor_user_id"] = _as_int(
                arguments.get("commitment_actor_user_id"),
                "commitment_actor_user_id",
            )
    elif arguments.get("commitment_actor_user_id") is not None:
        raise ValueError("commitment_actor_user_id")
    return command


def _create_task_command_hash(command):
    return hashlib.sha256(
        json.dumps(
            command,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _task_as_legacy_create_command(task):
    due_date = task.end_date or task.start_date
    due_time = task.end_time or task.start_time
    command = {
        "title": str(task.title or "").strip(),
        "description": str(task.description or "").strip(),
        "responsible_user_id": task.primary_responsible_id,
        "due_date": due_date.isoformat() if due_date else None,
        "due_time": due_time.strftime("%H:%M") if due_time else None,
        "client_id": task.client_id,
        "priority": task.priority or ServiceTask.PRIORITY_NORMAL,
    }
    payload = task.payload_json if isinstance(task.payload_json, dict) else {}
    if payload.get("source_call_id") is not None:
        command.update({
            "source_call_id": payload.get("source_call_id"),
            "commitment_index": payload.get("commitment_index"),
            "commitment_proposal_id": payload.get("commitment_proposal_id"),
        })
        if payload.get("commitment_actor_user_id") is not None:
            command["commitment_actor_user_id"] = payload.get("commitment_actor_user_id")
    return command


def _validated_call_commitment(organization, command, actor=None):
    call_id = command.get("source_call_id")
    if call_id is None:
        return None
    analysis = (
        CallAnalysis.objects.select_for_update()
        .select_related("call")
        .filter(
            call_id=call_id,
            call__organization=organization,
            status=CallAnalysis.STATUS_READY,
        )
        .first()
    )
    if not analysis or not can_read_call(actor, analysis.call, media=True):
        raise ValueError("commitment_proposal_id")
    facts = analysis.facts if isinstance(analysis.facts, dict) else {}
    commitments = facts.get("commitments")
    index = command["commitment_index"]
    if not isinstance(commitments, list) or index >= len(commitments):
        raise ValueError("commitment_proposal_id")
    commitment = commitments[index]
    if not isinstance(commitment, dict):
        raise ValueError("commitment_proposal_id")
    if commitment_proposal_id(call_id, index, commitment) != command["commitment_proposal_id"]:
        raise ValueError("commitment_proposal_id")
    if not commitment_is_ready_for_review(analysis.call, commitment):
        raise ValueError("commitment_proposal_id")
    actor = str(commitment.get("actor") or "").strip().lower()
    if actor not in {ACTOR_EMPLOYEE, ACTOR_CLIENT}:
        raise ValueError("commitment_proposal_id")
    actor_user_id = command.get("commitment_actor_user_id")
    participants = {
        user_id for user_id in (analysis.call.employee_id, analysis.call.peer_employee_id)
        if user_id
    }
    if analysis.call.direction == PhoneCall.DIRECTION_INTERNAL:
        active_participants = set(
            OrganizationAccess.objects.filter(
                organization=organization,
                user_id__in=participants,
                user__is_active=True,
            ).values_list("user_id", flat=True)
        )
        if len(participants) != 2 or active_participants != participants:
            raise ValueError("commitment_proposal_id")
        if actor != ACTOR_EMPLOYEE or actor_user_id not in participants:
            raise ValueError("commitment_actor_user_id")
    elif actor == ACTOR_EMPLOYEE:
        if actor_user_id != analysis.call.employee_id or not OrganizationAccess.objects.filter(
            organization=organization,
            user_id=actor_user_id,
            user__is_active=True,
        ).exists():
            raise ValueError("commitment_actor_user_id")
    elif actor == ACTOR_CLIENT:
        if actor_user_id is not None:
            raise ValueError("commitment_actor_user_id")
    return analysis.call, commitment


@transaction.atomic
def _create_task(authenticated, organization, arguments):
    actor = _authorized_actor(authenticated, organization)
    _reject_unknown(
        arguments,
        {
            "idempotency_key",
            "title",
            "description",
            "responsible_user_id",
            "due_date",
            "due_time",
            "client_id",
            "priority",
            "source_call_id",
            "commitment_index",
            "commitment_proposal_id",
            "commitment_actor_user_id",
        },
    )
    key = _as_text(
        arguments.get("idempotency_key"),
        "idempotency_key",
        required=True,
        maximum=80,
    )
    command = _normalized_create_task_command(arguments)
    command_hash = _create_task_command_hash(command)

    # Serialize create requests per organization so concurrent MCP retries
    # cannot both pass the JSON idempotency lookup before either insert commits.
    organization = Organization.objects.select_for_update().get(pk=organization.pk)
    if command.get("source_call_id") is not None:
        source_call_gate = PhoneCall.objects.select_for_update().filter(
            pk=command["source_call_id"],
            organization=organization,
        ).first()
        if not source_call_gate or not can_read_call(actor, source_call_gate, media=True):
            raise ValueError("commitment_proposal_id")
    if (
        command.get("source_call_id") is not None
        and key != command["commitment_proposal_id"]
    ):
        raise ValueError("idempotency_key")
    existing = (
        ServiceTask.objects.select_for_update()
        .select_related("primary_responsible", "created_by")
        .filter(
            organization=organization,
            payload_json__operations_mcp_idempotency_key=key,
        )
        .first()
    )
    actor = _authorized_actor(authenticated, organization)
    if existing:
        payload = (
            dict(existing.payload_json)
            if isinstance(existing.payload_json, dict)
            else {}
        )
        stored_hash = payload.get(CREATE_COMMAND_HASH_PAYLOAD_KEY)
        if isinstance(stored_hash, str) and stored_hash:
            if stored_hash != command_hash:
                raise ValueError("idempotency_key")
        else:
            # Compatibility for tasks created before command hashes existed.
            # We can safely adopt the key only while the current task still
            # exactly represents the original creation command.
            if _task_as_legacy_create_command(existing) != command:
                raise ValueError("idempotency_key")
            payload[CREATE_COMMAND_HASH_PAYLOAD_KEY] = command_hash
            existing.payload_json = payload
            existing.save(update_fields=["payload_json", "updated_at"])

        if existing.primary_responsible:
            _ensure_assignment_delivery(
                existing,
                existing.primary_responsible,
                existing.created_by,
            )
        return {"created": False, "task": _task_data(existing)}

    linked_commitment = None
    if command.get("source_call_id") is not None:
        already_created = (
            ServiceTask.objects.select_for_update()
            .filter(
                organization=organization,
                task_type=ServiceTask.TYPE_CRM_FOLLOWUP,
                payload_json__source_call_id=command["source_call_id"],
                payload_json__commitment_index=command["commitment_index"],
            )
            .first()
        )
        if already_created:
            return {"created": False, "task": _task_data(already_created)}
        linked_commitment = _validated_call_commitment(organization, command, actor=actor)

    responsible = _locked_staff_user(
        organization,
        command["responsible_user_id"],
    )
    if not responsible:
        raise ValueError("responsible_user_id")

    client = None
    if command["client_id"] is not None:
        client = Client.objects.filter(
            pk=command["client_id"],
            organization=organization,
        ).first()
        if not client:
            raise ValueError("client_id")
    source_call = linked_commitment[0] if linked_commitment else None
    commitment = linked_commitment[1] if linked_commitment else None
    if source_call:
        if client and source_call.client_id and client.pk != source_call.client_id:
            raise ValueError("client_id")
        if client is None and source_call.client_id:
            client = source_call.client
        if commitment and str(commitment.get("actor") or "").strip().lower() == ACTOR_CLIENT and client is None:
            raise ValueError("client_id")

    due_date = date.fromisoformat(command["due_date"])
    due_time = (
        datetime.strptime(command["due_time"], "%H:%M").time()
        if command["due_time"]
        else None
    )
    due_at = None
    if due_time:
        due_at = datetime.combine(due_date, due_time).replace(
            tzinfo=_communication_zone()
        )

    task = ServiceTask.objects.create(
        organization=organization,
        title=command["title"],
        description=command["description"],
        start_date=due_date,
        end_date=due_date,
        start_time=due_time,
        end_time=due_time,
        task_type=ServiceTask.TYPE_CRM_FOLLOWUP,
        source_type=(
            ServiceTask.SOURCE_SYSTEM if source_call else ServiceTask.SOURCE_MANAGER
        ),
        status=(
            ServiceTask.STATUS_WAITING
            if commitment and str(commitment.get("actor") or "").lower() == ACTOR_CLIENT
            else ServiceTask.STATUS_NEW
        ),
        visibility=ServiceTask.VISIBILITY_PRIVATE,
        priority=command["priority"],
        client=client,
        created_by=actor,
        primary_responsible=responsible,
        auto_created=True,
        is_editable=True,
        due_at=due_at,
        payload_json={
            "source": "call_analysis" if source_call else "operations_mcp",
            "operations_mcp_idempotency_key": key,
            CREATE_COMMAND_HASH_PAYLOAD_KEY: command_hash,
            "operations_mcp_grant_id": authenticated.grant.id,
            **(
                {
                    "source_call_id": source_call.pk,
                    "commitment_index": command["commitment_index"],
                    "commitment_proposal_id": command["commitment_proposal_id"],
                    **(
                        {"commitment_actor_user_id": command["commitment_actor_user_id"]}
                        if command.get("commitment_actor_user_id") is not None
                        else {}
                    ),
                    "actor": str(commitment.get("actor") or "").strip().lower(),
                    "kind": str(commitment.get("kind") or "other")[:80],
                    "confidence": str(commitment.get("confidence") or "").strip().lower(),
                    "evidence": str(commitment.get("evidence") or "")[:2000],
                    **(
                        {"commitment_actor_client_id": client.pk}
                        if str(commitment.get("actor") or "").strip().lower() == ACTOR_CLIENT
                        and client
                        else {}
                    ),
                }
                if source_call and commitment
                else {}
            ),
        },
    )
    task.responsibles.add(responsible)
    ServiceTaskChange.objects.create(
        task=task,
        changed_by=actor,
        action=ServiceTaskChange.ACTION_CREATED,
        new_value=task.title,
    )
    _ensure_assignment_delivery(task, responsible, actor)
    return {"created": True, "task": _task_data(task)}


@transaction.atomic
def _reschedule_task(authenticated, organization, arguments):
    actor = _authorized_actor(authenticated, organization)
    _reject_unknown(arguments, {"task_id", "due_date", "due_time", "reason"})
    task_id = _as_int(arguments.get("task_id"), "task_id")
    due_date = _as_date(arguments.get("due_date"), "due_date")
    due_time = _as_time(arguments.get("due_time"), "due_time")
    reason = _as_text(arguments.get("reason"), "reason", required=True, maximum=500)
    task = _task_for_org(organization, task_id, for_update=True)
    if (
        not task
        or task_source_is_private(task, user=actor)
        or task.task_type != ServiceTask.TYPE_CRM_FOLLOWUP
        or task.is_archived
        or task.completed_at
        or task.status in {ServiceTask.STATUS_DONE, ServiceTask.STATUS_CANCELLED}
    ):
        raise ValueError("task_id")
    actor = _authorized_actor(authenticated, organization)
    waiting, _check = waiting_control(task)
    old_date = None if waiting else (task.end_date or task.start_date)
    old_time = None if waiting else (task.end_time or task.start_time)
    old = "waiting_without_appointment" if waiting else f"{old_date} {old_time or ''}".strip()
    new_time = due_time if arguments.get("due_time") is not None else old_time
    if not waiting and old_date == due_date and old_time == new_time:
        return {"changed": False, "task": _task_data(task)}
    waiting_fields = release_waiting_schedule(task) if waiting else []
    task.start_date = due_date
    task.end_date = due_date
    task.start_time = new_time
    task.end_time = new_time
    task.due_at = (
        datetime.combine(due_date, new_time).replace(tzinfo=_communication_zone())
        if new_time
        else None
    )
    task.save(update_fields=["start_date", "end_date", "start_time", "end_time", "due_at", "updated_at", *waiting_fields])
    ServiceTaskChange.objects.create(
        task=task,
        changed_by=actor,
        action=ServiceTaskChange.ACTION_MOVED,
        field_name="deadline",
        old_value=old,
        new_value=f"{due_date.isoformat()} {new_time.strftime('%H:%M') if new_time else ''} | {reason}".strip(),
    )
    return {"changed": True, "task": _task_data(task)}


@transaction.atomic
def _complete_task(authenticated, organization, arguments):
    actor = _authorized_actor(authenticated, organization)
    _reject_unknown(arguments, {"task_id", "comment"})
    task_id = _as_int(arguments.get("task_id"), "task_id")
    comment = _as_text(arguments.get("comment"), "comment", maximum=1000)
    task = locked_task_for_completion(organization=organization, task_id=task_id)
    if (
        not task
        or task_source_is_private(task, user=actor)
        or task.task_type != ServiceTask.TYPE_CRM_FOLLOWUP
    ):
        raise ValueError("task_id")
    actor = _authorized_actor(authenticated, organization)
    if task.is_completed_archive or task.completed_at or task.status == ServiceTask.STATUS_DONE:
        return {"completed": False, "task": _task_data(task)}
    if task.is_archived or task.status == ServiceTask.STATUS_CANCELLED:
        raise ValueError("task_id")
    waiting_fields = release_waiting_schedule(task, mode="complete", status=ServiceTask.STATUS_DONE)
    task.status = ServiceTask.STATUS_DONE
    task.save(update_fields=["status", "updated_at", *waiting_fields])
    archive_task(task, ServiceTask.ARCHIVE_REASON_COMPLETED, actor)
    ServiceTaskChange.objects.create(
        task=task,
        changed_by=actor,
        action=ServiceTaskChange.ACTION_COMPLETED,
        new_value=comment,
    )
    task.refresh_from_db()
    return {"completed": True, "task": _task_data(task)}


@transaction.atomic
def _send_employee_notification(authenticated, organization, arguments):
    actor = _authorized_actor(authenticated, organization)
    _reject_unknown(arguments, {"employee_user_id", "title", "message", "dedupe_key", "task_id"})
    employee_id = _as_int(arguments.get("employee_user_id"), "employee_user_id")
    title = _as_text(arguments.get("title"), "title", required=True, maximum=200)
    message = _as_text(arguments.get("message"), "message", required=True, maximum=2000)
    key = _as_text(arguments.get("dedupe_key"), "dedupe_key", required=True, maximum=80)
    task_id = _as_int(arguments.get("task_id"), "task_id")

    task = (
        ServiceTask.objects.select_for_update()
        .select_related("primary_responsible")
        .prefetch_related("responsibles")
        .filter(pk=task_id, organization=organization, task_type=ServiceTask.TYPE_CRM_FOLLOWUP)
        .first()
    )
    if (
        not task
        or task_source_is_private(task, user=actor)
        or task.is_archived
        or task.completed_at
        or task.status in {ServiceTask.STATUS_DONE, ServiceTask.STATUS_CANCELLED}
    ):
        raise ValueError("task_id")
    actor = _authorized_actor(authenticated, organization)

    participant_ids = {user.id for user in task.responsibles.all()}
    if task.primary_responsible_id:
        participant_ids.add(task.primary_responsible_id)
    if employee_id not in participant_ids:
        raise ValueError("employee_user_id")
    employee = _locked_task_recipient(task, employee_id)
    if not employee:
        raise ValueError("employee_user_id")

    payload, deliveries = _notification_deliveries(task)
    marker = f"{employee.id}:{key}"
    existing = deliveries.get(marker)
    if isinstance(existing, dict):
        if (
            existing.get("employee_user_id") != employee.id
            or str(existing.get("title") or "") != title
            or str(existing.get("message") or "") != message
        ):
            raise ValueError("dedupe_key")
        if _push_delivery_is_pending(existing):
            _schedule_employee_notification_push(task.id, marker)
        return {"created_notifications": 0, "employee_user_id": employee.id}
    if len(deliveries) >= 50:
        raise ValueError("dedupe_key")

    action_url = reverse("task_edit", kwargs={"task_id": task.id})
    created = notify_users(
        [employee],
        title=title,
        message=message,
        kind="task_assignment",
        level="info",
        action_url=action_url,
        organization=organization,
        dedupe_key=f"operations_mcp:{task.id}:{key}",
        send_in_app=True,
        send_push=False,
    )
    notification = created[0] if created else None

    deliveries[marker] = {
        "employee_user_id": employee.id,
        "title": title,
        "message": message,
        "action_url": action_url,
        "notification_id": notification.id if notification else None,
        "notification_dedupe_key": f"operations_mcp:{task.id}:{key}",
        "push_delivery_result": (
            "pending_retry" if _profile_allows_push(employee) else "blocked_push_disabled"
        ),
    }
    payload[EMPLOYEE_NOTIFICATION_DELIVERIES_PAYLOAD_KEY] = deliveries
    _save_push_payload(task, payload)

    if deliveries[marker]["push_delivery_result"] == "pending_retry":
        _schedule_employee_notification_push(task.id, marker)

    return {"created_notifications": len(created), "employee_user_id": employee.id}


@transaction.atomic
def _tool_dispatch(authenticated, name, arguments):
    organization = target_organization()
    if name == "list_task_events":
        # Lock ordering is counter -> organization -> token/grant -> actor/access.
        # Privacy-setting updates take organization -> user -> access, so taking
        # the organization lock before authorization avoids an inversion.
        counter = OperationsTaskEventCounter.objects.select_for_update().get(
            pk=TASK_EVENT_COUNTER_KEY
        )
        organization = Organization.objects.select_for_update().get(pk=organization.pk)
    authenticated = revalidate_authenticated_request(authenticated)
    # Hold current actor/access rows for the entire tool transaction. This also
    # closes the revoke-after-auth race for read-only tools.
    actor = _authorized_actor(authenticated, organization)
    if name == "list_task_events":
        return _list_task_events(organization, arguments, counter, actor=actor)
    if name == "list_control_tasks":
        return _list_control_tasks(organization, arguments, actor=actor)
    if name == "get_call_analysis":
        return _get_call_analysis(organization, arguments, actor=actor)
    if name == "create_task":
        return _create_task(authenticated, organization, arguments)
    if name == "reschedule_task":
        return _reschedule_task(authenticated, organization, arguments)
    if name == "complete_task":
        return _complete_task(authenticated, organization, arguments)
    if name == "send_employee_notification":
        return _send_employee_notification(authenticated, organization, arguments)
    raise ValueError("unknown tool")


def _audit(authenticated, name, *, result, started, response_bytes=0):
    organization = target_organization()
    FinanceMcpAuditEvent.objects.create(
        principal=authenticated.principal,
        grant=authenticated.grant,
        tool_name=f"operations.{str(name)[:88]}",
        organization_ids=[organization.id],
        result=result,
        duration_ms=max(0, int((monotonic() - started) * 1000)),
        response_bytes=max(0, int(response_bytes)),
    )


def _challenge(*, error=None, description=None):
    values = [
        f'resource_metadata="{protected_resource_metadata_url()}"',
        f'scope="{OPERATIONS_SCOPE}"',
        f'error="{error}"' if error else None,
        f'error_description="{description}"' if description else None,
    ]
    return "Bearer " + ", ".join(value for value in values if value)


def _tool_auth_required(request_id, *, protocol_version):
    return transport._mcp_response(
        transport._jsonrpc_result(
            request_id,
            {
                "content": [{"type": "text", "text": "Authentication required before Service2 operational actions can run."}],
                "_meta": {"mcp/www_authenticate": [_challenge(error="insufficient_scope", description="Link Service2 Operations to continue")]},
                "isError": True,
            },
        ),
        protocol_version=protocol_version,
    )


def _http_auth_required(*, protocol_version):
    response = transport._mcp_response(
        transport._jsonrpc_error(None, -32001, "Operations MCP requires a valid Bearer token."),
        status=401,
        protocol_version=protocol_version,
    )
    response["WWW-Authenticate"] = _challenge()
    return response


@csrf_exempt
def operations_mcp(request):
    protocol_version = transport._protocol_version(request)
    if not is_enabled():
        return transport._no_store(HttpResponseNotFound())
    try:
        protected_resource_metadata()
        origin_allowed = operations_mcp_origin_is_allowed(request.headers.get("Origin"))
    except OperationsMcpConfigurationError:
        return transport._mcp_empty(status=503, protocol_version=protocol_version)
    if not origin_allowed:
        return transport._mcp_empty(status=403, protocol_version=protocol_version)

    if request.method == "OPTIONS":
        response = transport._mcp_empty(status=204, protocol_version=protocol_version)
        response["Allow"] = "POST, OPTIONS"
        return response
    if request.method != "POST":
        response = transport._mcp_empty(status=405, protocol_version=protocol_version)
        response["Allow"] = "POST, OPTIONS"
        return response

    authorization = request.headers.get("Authorization")
    authenticated = None
    if authorization:
        try:
            authenticated = authenticate_bearer_header(authorization)
        except OperationsMcpOAuthError as exc:
            response = transport._mcp_response(
                transport._jsonrpc_error(None, -32001, "Operations MCP authentication failed."),
                status=exc.status,
                protocol_version=protocol_version,
            )
            response["WWW-Authenticate"] = _challenge(error=exc.error, description=exc.description)
            return response

    payload, error_response = transport._require_json_mcp_request(request, protocol_version=protocol_version)
    if error_response is not None:
        if not authorization:
            return _http_auth_required(protocol_version=protocol_version)
        return error_response

    request_id = payload.get("id")
    params = payload.get("params", {})
    if not isinstance(params, dict):
        if not authorization:
            return _http_auth_required(protocol_version=protocol_version)
        return transport._mcp_response(
            transport._jsonrpc_error(request_id, -32602, "Invalid params"),
            protocol_version=protocol_version,
        )

    method = payload["method"]
    if method == "notifications/initialized":
        if "id" in payload:
            return transport._mcp_response(
                transport._jsonrpc_error(request_id, -32600, "notifications/initialized must not include an id"),
                status=400,
                protocol_version=protocol_version,
            )
        return transport._mcp_empty(status=202, protocol_version=protocol_version)

    if "id" not in payload:
        if not authorization:
            return _http_auth_required(protocol_version=protocol_version)
        return transport._mcp_empty(status=202, protocol_version=protocol_version)

    if method == "initialize":
        requested_version = params.get("protocolVersion")
        client_info = params.get("clientInfo")
        if (
            not isinstance(requested_version, str)
            or not isinstance(params.get("capabilities"), dict)
            or not isinstance(client_info, dict)
            or not isinstance(client_info.get("name"), str)
            or not client_info.get("name")
            or not isinstance(client_info.get("version"), str)
            or not client_info.get("version")
        ):
            if not authorization:
                return _http_auth_required(protocol_version=protocol_version)
            return transport._mcp_response(
                transport._jsonrpc_error(request_id, -32602, "Invalid initialize params"),
                protocol_version=protocol_version,
            )
        selected = requested_version if requested_version in transport.SUPPORTED_PROTOCOL_VERSIONS else transport.MCP_PROTOCOL_VERSION
        return transport._mcp_response(
            transport._jsonrpc_result(
                request_id,
                {
                    "protocolVersion": selected,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "service2-operations", "version": "1.0.0"},
                    "instructions": "Controlled Service2 task and notification actions. Finance and 1C writes are not available.",
                },
            ),
            protocol_version=selected,
        )

    if request.headers.get("MCP-Protocol-Version") not in transport.SUPPORTED_PROTOCOL_VERSIONS:
        if not authorization:
            return _http_auth_required(protocol_version=protocol_version)
        return transport._mcp_response(
            transport._jsonrpc_error(request_id, -32600, "Unsupported MCP-Protocol-Version"),
            status=400,
            protocol_version=protocol_version,
        )

    if method == "tools/list":
        return transport._mcp_response(
            transport._jsonrpc_result(
                request_id, {"tools": _tool_definitions()}
            ),
            protocol_version=protocol_version,
        )

    if method != "tools/call":
        return transport._mcp_response(
            transport._jsonrpc_error(request_id, -32601, "Method not found"),
            protocol_version=protocol_version,
        )
    if authenticated is None:
        return _tool_auth_required(request_id, protocol_version=protocol_version)

    name = params.get("name")
    arguments = params.get("arguments", {})
    started = monotonic()
    if not isinstance(name, str) or name not in TOOL_NAMES or not isinstance(arguments, dict):
        _audit(authenticated, name, result="denied", started=started)
        return transport._mcp_response(
            transport._jsonrpc_error(request_id, -32602, "Unknown tool or invalid arguments"),
            protocol_version=protocol_version,
        )

    try:
        with transaction.atomic():
            data = _tool_dispatch(authenticated, name, arguments)
            response_bytes = len(
                json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            )
            _audit(
                authenticated,
                name,
                result="success",
                started=started,
                response_bytes=response_bytes,
            )
    except (ValueError, PermissionError):
        _audit(authenticated, name, result="denied", started=started)
        return transport._mcp_response(
            transport._jsonrpc_result(
                request_id,
                {
                    "content": [{"type": "text", "text": "Operations MCP rejected the request by server policy."}],
                    "isError": True,
                },
            ),
            protocol_version=protocol_version,
        )
    except Exception:
        _audit(authenticated, name, result="error", started=started)
        return transport._mcp_response(
            transport._jsonrpc_result(
                request_id,
                {
                    "content": [{"type": "text", "text": "Service2 could not safely perform the requested operation."}],
                    "isError": True,
                },
            ),
            protocol_version=protocol_version,
        )

    return transport._mcp_response(
        transport._jsonrpc_result(
            request_id,
            {
                "content": [{"type": "text", "text": "Service2 operation completed."}],
                "structuredContent": data,
                "isError": False,
            },
        ),
        protocol_version=protocol_version,
    )


def operations_protected_resource_metadata(request, policy=OPERATIONS):
    if request.method != "GET":
        response = HttpResponse(status=405)
        response["Allow"] = "GET"
        return transport._no_store(response)
    if not is_enabled(policy):
        return transport._no_store(HttpResponseNotFound())
    try:
        return transport._no_store(JsonResponse(protected_resource_metadata(policy)))
    except OperationsMcpConfigurationError:
        return transport._no_store(HttpResponseServerError())


def _single_value_params(query_dict):
    if any(len(values) != 1 for _key, values in query_dict.lists()):
        raise OperationsMcpOAuthError("invalid_request", "OAuth parameters must not repeat.")
    return {key: values[0] for key, values in query_dict.lists()}


def _oauth_error_page(_error):
    return transport._no_store(HttpResponseBadRequest("OAuth authorization request was rejected."))


_CONSENT_BINDING_SALT = "service2.operations-mcp.consent.v1"
_CONSENT_BINDING_MAX_AGE = 600


def _consent_binding(authorization, user=None):
    return signing.dumps(
        {
            "organization_id": authorization["organization_id"],
            "state": authorization["state"],
            "client_id": authorization["client"].client_id,
            "resource": authorization["resource"],
            "redirect_uri": authorization["redirect_uri"],
            "code_challenge": authorization["code_challenge"],
            "scopes": sorted(authorization["scopes"]),
            **({"user_id": user.pk} if authorization.get("chat_scope") else {}),
        },
        salt=_CONSENT_BINDING_SALT,
        compress=True,
    )


def _validate_consent_binding(value, authorization, user=None):
    if not isinstance(value, str) or not value:
        return False
    try:
        bound = signing.loads(
            value,
            salt=_CONSENT_BINDING_SALT,
            max_age=_CONSENT_BINDING_MAX_AGE,
        )
    except signing.BadSignature:
        return False
    expected = {
        "organization_id": authorization["organization_id"],
        "state": authorization["state"],
        "client_id": authorization["client"].client_id,
        "resource": authorization["resource"],
        "redirect_uri": authorization["redirect_uri"],
        "code_challenge": authorization["code_challenge"],
        "scopes": sorted(authorization["scopes"]),
        **({"user_id": user.pk} if authorization.get("chat_scope") else {}),
    }
    return bound == expected


@require_http_methods(["GET", "POST"])
def operations_oauth_authorize(request, policy=OPERATIONS):
    if not is_enabled(policy):
        return transport._no_store(HttpResponseNotFound())
    if not request.user.is_authenticated:
        return transport._no_store(redirect_to_login(request.get_full_path()))
    try:
        params = _single_value_params(request.GET if request.method == "GET" else request.POST)
        authorization = validate_authorization_request(params, policy)
    except (OperationsMcpOAuthError, OperationsMcpConfigurationError) as exc:
        return _oauth_error_page(exc)

    client = authorization["client"]
    from pool_service.operations_mcp_auth import authorization_is_allowed

    if not authorization_is_allowed(request.user, client, policy):
        return transport._no_store(
            redirect(
                authorization_redirect_uri(
                    authorization["redirect_uri"],
                    state=authorization["state"],
                    error="access_denied",
                )
            )
        )

    display_name = ""
    if authorization.get("chat_scope"):
        from pool_service.services.onec_chat_identity import mapped_author
        from pool_service.services.onec_write_connection import WriteError
        try:
            _author, display_name = mapped_author(request.user.pk, authorization["organization_id"])
        except WriteError:
            return transport._no_store(redirect(authorization_redirect_uri(
                authorization["redirect_uri"], state=authorization["state"], error="access_denied")))

    if request.method == "GET":
        response = transport._no_store(
            render(
                request,
                "pool_service/operations_mcp/authorize.html",
                {
                    "client": client,
                    "organizations": scoped_organizations(client, policy),
                    "onec_drafts": policy == ONEC_DRAFTS,
                    "onec_chat_identity": policy == ONEC_DRAFTS and getattr(settings, "ONEC_MCP_CHAT_IDENTITY_ENABLED", False),
                    "chat_consent": bool(authorization.get("chat_scope")),
                    "display_name": display_name,
                    "scope": " ".join(authorization["scopes"]),
                    "oauth_params": params,
                    "consent_binding": _consent_binding(authorization, request.user),
                },
            )
        )
        if authorization.get("chat_scope"):
            response["Referrer-Policy"] = "same-origin"
        return response

    if request.method == "POST" and not _validate_consent_binding(
        request.POST.get("consent_binding"),
        authorization,
        request.user,
    ):
        return transport._no_store(
            redirect(
                authorization_redirect_uri(
                    authorization["redirect_uri"],
                    state=authorization["state"],
                    error="access_denied",
                )
            )
        )

    if request.POST.get("decision") != "approve":
        return transport._no_store(
            redirect(
                authorization_redirect_uri(
                    authorization["redirect_uri"],
                    state=authorization["state"],
                    error="access_denied",
                )
            )
        )

    try:
        code = issue_authorization_code(authorization=authorization, user=request.user, policy=policy)
    except OperationsMcpOAuthError:
        return transport._no_store(
            redirect(
                authorization_redirect_uri(
                    authorization["redirect_uri"],
                    state=authorization["state"],
                    error="access_denied",
                )
            )
        )
    return transport._no_store(
        redirect(
            authorization_redirect_uri(
                authorization["redirect_uri"],
                code=code,
                state=authorization["state"],
            )
        )
    )


@csrf_exempt
@require_http_methods(["POST"])
def operations_oauth_token(request, policy=OPERATIONS):
    if not is_enabled(policy):
        return transport._no_store(HttpResponseNotFound())
    if request.content_type != "application/x-www-form-urlencoded":
        return transport._no_store(
            JsonResponse(
                {
                    "error": "invalid_request",
                    "error_description": "Content-Type must be application/x-www-form-urlencoded",
                },
                status=415,
            )
        )
    try:
        result = exchange_token(_single_value_params(request.POST), policy)
    except OperationsMcpOAuthError as exc:
        response = JsonResponse(
            {"error": exc.error, "error_description": exc.description},
            status=exc.status,
        )
        if exc.status == 401:
            response["WWW-Authenticate"] = 'Basic realm="service2-operations"'
        return transport._no_store(response)
    except OperationsMcpConfigurationError:
        return transport._no_store(HttpResponseServerError())
    return transport._no_store(JsonResponse(result))


__all__ = [
    "TOOL_NAMES",
    "operations_mcp",
    "operations_oauth_authorize",
    "operations_oauth_token",
    "operations_protected_resource_metadata",
]
