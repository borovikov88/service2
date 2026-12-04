"""Atomic, authorized lead qualification. No accounting or communication writes."""
from pool_service.services.crm_role_runtime import resolve_crm_capabilities
from datetime import datetime, timezone as datetime_timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import router, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from pool_service.crm_commercial_models import (
    CANONICAL_KEY, CrmAccess, CrmCommand, CrmDeal, CrmDealNextAction, CrmEvent, CrmLead,
    CrmLeadDealLink, CrmDealTaskLink, CrmLeadSource, CrmLeadTaskLink, CrmLeadThread, CrmPipeline, CrmStage,
)
from pool_service.models import Client, Employee, OrganizationAccess, ServiceTask, ServiceTaskChange
from pool_service.services.crm_commercial_commands import (
    CARD_FIELDS, PREPARATORY_STAGES, CommercialConflict, _locked_organization,
    _new_next_task, _next_action_values, _normalize as _normalize_deal, _positive_id, _set_card_fields, _validate_task_link,
)

CAPABILITIES = {
    "lead.create": ("create_own_leads",),
    "lead.new_need": ("create_own_leads",),
    "lead.take": ("take_leads",),
    "lead.disposition": ("transition_own_leads",),
    "lead.acknowledge": ("edit_own_leads",),
    "lead.edit": ("edit_own_leads",),
    "lead.comment": ("edit_own_leads",),
    "lead.transition": ("transition_own_leads",),
    "lead.complete_customer": ("transition_own_leads",),
    "lead.qualify": ("qualify_own_leads", "create_own_deals", "manage_own_next_action"),
    "lead.add_deal": ("qualify_own_leads", "create_own_deals", "manage_own_next_action"),
}
EDIT_FIELDS = {"title", "need", "client_id", "contact_id", "direction", "specialization", "location", "desired_at",
               "acquisition_source", "first_contact_channel", "budget_kind", "budget_min", "budget_max", "currency"}
ACTIVE_STATES = {"working", "qualifying", "waiting", "deferred"}
CLOSE_RESULTS = {"linked", "non_target", "spam", "duplicate", "no_deal"}


def lead_column(lead):
    if lead.is_archived:
        return "deleted"
    if lead.status == "closed" and lead.result == "spam":
        return "spam"
    if lead.status == "new" or lead.needs_review:
        return "unparsed"
    if lead.status == "closed" and lead.result == "lost":
        return "failed"
    return "history" if lead.status == "closed" else "working"


def _authorize_lead(using, actor_id, organization, kind):
    actor = get_user_model().objects.using(using).select_for_update().filter(pk=actor_id).first()
    memberships = list(OrganizationAccess.objects.using(using).select_for_update().filter(
        user_id=actor_id, organization=organization).order_by("pk"))
    employees = list(Employee.objects.using(using).select_for_update().filter(
        user_id=actor_id, organization=organization).order_by("pk"))
    grant = resolve_crm_capabilities(actor_id, organization.pk, using=using, lock=True)
    caps = ("view_leads",) + CAPABILITIES[kind]
    if (not actor or not actor.is_active or not memberships or not organization.crm_v2_read
            or not organization.crm_v2_write or not grant or not all(getattr(grant, cap) for cap in caps)
            or any(not employee.is_active or employee.employment_status == Employee.STATUS_DISMISSED for employee in employees)):
        raise PermissionDenied("Current lead command access unavailable.")
    if kind in {"lead.qualify", "lead.add_deal"}:
        from pool_service.services.crm_commercial_access import can_view_team_deals
        if not can_view_team_deals(actor, organization):
            raise PermissionDenied("Qualification deal access unavailable.")
    if kind == "lead.complete_customer":
        from .crm_conversion_contacts import _authorize
        _authorize(using, actor, organization)
    return actor


def _text(value, limit, required=False):
    if type(value) is not str:
        raise ValidationError("CRM text must be a string.")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise ValidationError("CRM text is empty or too long.")
    return value


def _date(value):
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = parse_datetime(value)
        except ValueError as exc:
            raise ValidationError("Invalid CRM date.") from exc
    if not isinstance(value, datetime) or timezone.is_naive(value):
        raise ValidationError("CRM dates require a timezone.")
    try:
        return value.astimezone(datetime_timezone.utc).isoformat()
    except (OverflowError, ValueError) as exc:
        raise ValidationError("CRM date outside supported range.") from exc


def _normalize(kind, changes):
    if type(kind) is not str or kind not in CAPABILITIES or type(changes) is not dict:
        raise ValidationError("Unknown lead command.")
    allowed = {
        "lead.create": EDIT_FIELDS | {"next_action", "responsible_id"},
        "lead.new_need": EDIT_FIELDS | {"next_action", "responsible_id"},
        "lead.take": {"next_action", "callback_task_id"},
        "lead.disposition": {"column", "reason", "next_action", "expected_task_version", "target_deal_id"},
        "lead.acknowledge": set(),
        "lead.edit": EDIT_FIELDS | {"next_action", "expected_task_version"},
        "lead.comment": {"body"},
        "lead.transition": {"status", "result", "reason", "follow_up_at", "target_deal_id", "target_lead_id", "next_action", "expected_task_version"},
        "lead.complete_customer": {"customer", "reason", "expected_task_version", "source_phone_version"},
        "lead.qualify": {"deals", "need", "reason", "expected_task_version", "source_phone_version"},
        "lead.add_deal": {"deals", "reason"},
    }[kind]
    if (not changes and kind != "lead.acknowledge") or not set(changes) <= allowed:
        raise ValidationError("Fields unavailable for this lead command.")
    required = {
        "lead.create": {"title", "need", "next_action"}, "lead.new_need": {"title", "need", "next_action"},
        "lead.disposition": {"column"}, "lead.transition": {"status"},
        "lead.complete_customer": {"customer"},
        "lead.qualify": {"deals"}, "lead.add_deal": {"deals"},
    }.get(kind, set())
    if kind == "lead.take" and len(changes) != 1:
        raise ValidationError("Выберите одно следующее действие.")
    if not required <= set(changes):
        raise ValidationError("Required lead fields are missing.")
    result = {}
    limits = {"title": 255, "body": 4000, "need": 10000, "specialization": 40, "location": 255,
              "acquisition_source": 80, "first_contact_channel": 40, "currency": 3, "reason": 500,
              "column": 16, "direction": 24, "status": 16, "budget_kind": 8, "result": 16, "expected_task_version": 64}
    for name, value in changes.items():
        if name in limits:
            result[name] = _text(value, limits[name], required=name in {"title", "body", "status", "result", "expected_task_version"})
        elif name in {"desired_at", "follow_up_at"}:
            result[name] = _date(value)
        elif name.endswith("_id"):
            result[name] = None if name in {"client_id", "contact_id"} and value is None else _positive_id(value)
        elif name == "next_action":
            result[name] = _next_action_values(value)
        elif name == "source_phone_version":
            if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
                raise ValidationError("Обновите карточку лида перед сохранением телефона.")
            result[name] = value
        elif name == "customer":
            from .crm_conversion_contacts import normalize_customer
            result[name] = normalize_customer(value)
        elif name in {"budget_min", "budget_max"}:
            if value is None:
                result[name] = None
            else:
                if type(value) not in {str, int, Decimal}:
                    raise ValidationError("Invalid lead budget.")
                try:
                    number = Decimal(value)
                except InvalidOperation as exc:
                    raise ValidationError("Invalid lead budget.") from exc
                if not number.is_finite() or number < 0 or number > Decimal("9999999999999999.99") or number.as_tuple().exponent < -2:
                    raise ValidationError("Invalid lead budget.")
                result[name] = format(number, ".2f")
        elif name == "deals":
            if type(value) is not list or not 1 <= len(value) <= 10:
                raise ValidationError("Qualification requires one to ten independent deals.")
            rows = []
            for row in value:
                if type(row) is not dict or not {"pipeline_id", "title", "next_action"} <= set(row) or not set(row) <= {"pipeline_id", "title", "next_action", "client_id", "new_contact", "customer", "reuse_next_action", "responsible_id", "card_fields"}:
                    raise ValidationError("Each deal requires a pipeline, title and next action.")
                if len({'client_id', 'new_contact', 'customer'} & set(row)) > 1:
                    raise ValidationError('Выберите один способ заполнения контакта и компании.')
                normalized = {"pipeline_id": _positive_id(row["pipeline_id"]),
                              "title": _text(row["title"], 255, True), "next_action": _next_action_values(row["next_action"])}
                if "responsible_id" in row:
                    normalized["responsible_id"] = _positive_id(row["responsible_id"])
                if "card_fields" in row:
                    fields = row["card_fields"]
                    if type(fields) is not dict or not fields.keys() <= CARD_FIELDS:
                        raise ValidationError("Некорректные поля сделки.")
                    normalized["card_fields"] = _normalize_deal("deal.edit", fields) if fields else {}
                if "client_id" in row:
                    normalized["client_id"] = _positive_id(row["client_id"])
                if "new_contact" in row:
                    if "client_id" in row: raise ValidationError("Choose an existing or new contact, not both.")
                    from .crm_conversion_contacts import normalize_contact
                    normalized["new_contact"] = normalize_contact(row["new_contact"])
                if "customer" in row:
                    from .crm_conversion_contacts import normalize_customer
                    normalized["customer"] = normalize_customer(row["customer"])
                if "reuse_next_action" in row:
                    if type(row["reuse_next_action"]) is not bool: raise ValidationError("Invalid task transfer.")
                    normalized["reuse_next_action"] = row["reuse_next_action"]
                rows.append(normalized)
            result[name] = rows
    if result.get("direction", "") not in {"", "construction", "service", "retail", "tender"}:
        raise ValidationError("Unknown lead direction.")
    if "expected_task_version" in result and (len(result["expected_task_version"]) != 64 or any(c not in "0123456789abcdef" for c in result["expected_task_version"])):
        raise ValidationError("Invalid next-action version.")
    return result


def _client(using, organization_id, client_id):
    if client_id is None:
        return None
    from pool_service.client_queries import active_clients
    client = active_clients(Client.objects.using(using).select_for_update()).filter(pk=client_id, organization_id=organization_id).first()
    if client is None:
        raise PermissionDenied("Lead client unavailable in this organization.")
    return client


def _single_source_call_id(using, lead):
    call_ids = list(CrmLeadSource.objects.using(using).filter(
        lead_id__in=[lead.pk, lead.origin_lead_id], organization_id=lead.organization_id,
        inbox__source_type="call").values_list("inbox__source_id", flat=True).distinct()[:2])
    return call_ids[0] if len(call_ids) == 1 else None


def create_lead_next_task(using, actor, lead, values):
    """Create a human-selected follow-up. Automatic intake must not invent an SLA."""
    values = _next_action_values(values)
    due = parse_datetime(values["due_at"])
    local = due.astimezone(ZoneInfo(getattr(settings, "COMMUNICATION_TIME_ZONE", "Asia/Barnaul")))
    payload = {"crm_lead": {"lead_id": lead.pk}}
    call_id = _single_source_call_id(using, lead)
    if call_id:
        payload["source_call_id"] = call_id
    task = ServiceTask.objects.using(using).create(
        organization_id=lead.organization_id, client_id=lead.client_id,
        created_by=actor, primary_responsible=lead.assignee or actor, title=values["title"],
        task_type=ServiceTask.TYPE_CRM_FOLLOWUP, source_type=ServiceTask.SOURCE_MANAGER,
        visibility=ServiceTask.VISIBILITY_PRIVATE, due_at=due,
        start_date=local.date(), end_date=local.date(), start_time=local.time(), end_time=local.time(),
        payload_json=payload,
    )
    task.responsibles.add(lead.assignee or actor)
    CrmLeadTaskLink.objects.using(using).create(organization_id=lead.organization_id, lead=lead, task=task, created_by=actor)
    ServiceTaskChange.objects.using(using).create(task=task, changed_by=actor,
        action=ServiceTaskChange.ACTION_CREATED, field_name="crm_lead_next_action")
    lead.next_task = task
    return task


def _terminal(task):
    return not task or task.is_archived or task.completed_at or task.status in {ServiceTask.STATUS_DONE, ServiceTask.STATUS_CANCELLED}


def _validate_task(using, lead, task, actor):
    if not task:
        return
    link = CrmLeadTaskLink.objects.using(using).filter(lead_id=lead.pk, task_id=task.pk, organization_id=lead.organization_id).first()
    if not link or task.organization_id != lead.organization_id:
        raise PermissionDenied("Lead next action unavailable.")
    link.full_clean()
    from pool_service.services.task_feedback_permissions import lock_feedback_actor
    lock_feedback_actor(task, actor)


def _set_next(using, actor, lead, task, values, expected_version):
    if _terminal(task):
        return create_lead_next_task(using, actor, lead, values)
    from pool_service.services.task_feedback import version_for
    if expected_version is None or version_for(task) != expected_version:
        raise CommercialConflict("Следующее действие уже изменено. Обновите карточку.")
    if not task.is_editable or task.status == ServiceTask.STATUS_WAITING:
        raise ValidationError("Измените режим ожидания в карточке задачи.")
    due = parse_datetime(values["due_at"])
    local = due.astimezone(ZoneInfo(getattr(settings, "COMMUNICATION_TIME_ZONE", "Asia/Barnaul")))
    task.title, task.due_at, task.client_id = values["title"], due, lead.client_id
    task.start_date = task.end_date = local.date()
    task.start_time = task.end_time = local.time()
    task.save(update_fields=["title", "due_at", "client", "start_date", "end_date", "start_time", "end_time", "updated_at"])
    ServiceTaskChange.objects.using(using).create(task=task, changed_by=actor,
        action=ServiceTaskChange.ACTION_UPDATED, field_name="crm_lead_next_action")
    return task


def _finish_next(using, actor, lead, task):
    if _terminal(task):
        return
    # Closing qualification supersedes its reminder; it does not claim a call
    # happened or mark unrelated operational/deal tasks as complete.
    task.status = ServiceTask.STATUS_CANCELLED
    task.is_archived = True
    task.archived_at = timezone.now()
    task.archived_by = actor
    task.archived_reason = ServiceTask.ARCHIVE_REASON_MANUAL
    task.save(update_fields=["status", "is_archived", "archived_at", "archived_by", "archived_reason", "updated_at"])
    ServiceTaskChange.objects.using(using).create(task=task, changed_by=actor,
        action=ServiceTaskChange.ACTION_UPDATED, field_name="crm_lead_resolved")


def _write_fields(using, lead, values):
    if {"client_id", "contact_id"} & set(values):
        lead.identity_origin = "manual"
    if "title" in values:
        lead.title_is_manual = True
    for field in EDIT_FIELDS & set(values):
        value = values[field]
        if field in {"client_id", "contact_id"}:
            selected = _client(using, lead.organization_id, value)
            if field == "contact_id" and selected and selected.client_type != 'private':
                raise ValidationError('Контактом может быть только физическое лицо.')
        elif field == "desired_at":
            value = parse_datetime(value) if value else None
        setattr(lead, field, value)
    # Older clients submit only client_id. Preserve a company representative only
    # when its primary client is unchanged; never carry one to another customer.
    if 'client_id' in values and 'contact_id' not in values:
        client = _client(using, lead.organization_id, lead.client_id)
        previous_client = type(lead).objects.using(using).filter(pk=lead.pk).values_list('client_id', flat=True).first() if lead.pk else None
        if client and client.client_type == 'private':
            lead.contact_id = client.pk
        elif previous_client != lead.client_id:
            lead.contact_id = None
    if lead.contact_id and not lead.client_id:
        lead.client_id = lead.contact_id


def _new_lead(using, actor, organization, values, origin=None):
    lead = CrmLead(organization=organization, assignee=actor, status="working", revision=1,
                   acquisition_source="manual", first_contact_channel="manual", identity_origin="manual",
                   last_activity_at=timezone.now())
    lead.origin_lead = origin
    _write_fields(using, lead, values)
    lead.save(using=using)
    if "responsible_id" in values:
        from .crm_assignments import assignment_recipient
        lead.assignee = assignment_recipient(using, organization, values["responsible_id"], 'lead', subject=lead)
        lead.save(using=using)
    create_lead_next_task(using, actor, lead, values["next_action"])
    lead.save(using=using)
    return lead


def _visible(using, actor, organization, lead):
    from pool_service.services.crm_lead_access import can_read_lead
    if not can_read_lead(actor, organization, lead):
        raise PermissionDenied("Lead source unavailable under current access.")
    lead.full_clean()
    if lead.client_id:
        _client(using, organization.pk, lead.client_id)
    if lead.contact_id:
        _client(using, organization.pk, lead.contact_id)


def _existing_target(using, actor, organization, lead, values, *, replay=False):
    result = values.get("result", "")
    if result == "linked":
        if "target_deal_id" not in values or "target_lead_id" in values:
            raise ValidationError("Select the existing deal explicitly.")
        from pool_service.services.crm_commercial_access import deals_for_user
        target = deals_for_user(actor, organization).using(using).select_for_update().filter(pk=values["target_deal_id"]).first()
        if not target or (not replay and (target.is_archived or target.outcome != "open")):
            raise PermissionDenied("Existing deal unavailable.")
        target.full_clean()
        lead.linked_deal = target
    elif result == "duplicate":
        if "target_lead_id" not in values or "target_deal_id" in values:
            raise ValidationError("Select the original lead explicitly.")
        target = CrmLead.objects.using(using).select_for_update().filter(pk=values["target_lead_id"], organization=organization).first()
        if not target or target.pk == lead.pk or (not replay and (target.is_archived or target.status == "closed")):
            raise ValidationError("Original lead unavailable.")
        _visible(using, actor, organization, target)
        if not replay and target.assignee_id != actor.pk:
            raise PermissionDenied("Only own target leads may receive a continuation.")
        if not replay and (lead.origin_lead_id or target.origin_lead_id or CrmLead.objects.using(using).filter(duplicate_of=lead).exists()):
            raise ValidationError("Связанные цепочки требуют отдельного разбора; выберите независимую потребность.")
        lead.duplicate_of = target
    elif {"target_lead_id", "target_deal_id"} & set(values):
        raise ValidationError("Unexpected resolution target.")


def execute_lead_command(*, actor, organization, operation_key, command_type,
                         subject_id=None, expected_revision=None, changes):
    values = _normalize(command_type, changes)
    safe_card_edit = command_type == 'lead.comment' or (command_type == 'lead.edit' and bool(values)
        and set(values) <= {'title', 'need', 'location', 'specialization', 'desired_at',
                            'budget_kind', 'budget_min', 'budget_max', 'currency'})
    actor_id = _positive_id(getattr(actor, "pk", None))
    org_id = _positive_id(getattr(organization, "pk", None))
    if type(operation_key) is not str or len(operation_key) > 100:
        raise ValidationError("Invalid operation key.")
    CANONICAL_KEY(operation_key)
    if command_type == "lead.create":
        if subject_id is not None or expected_revision is not None:
            raise ValidationError("A new lead has no subject revision.")
    else:
        _positive_id(subject_id)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValidationError("Expected lead revision required.")
    payload = {"actor_id": actor_id, "organization_id": org_id, "command_type": command_type,
               "subject_id": subject_id, "expected_revision": expected_revision, "changes": values}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    using = router.db_for_write(CrmCommand)
    with transaction.atomic(using=using):
        organization = _locked_organization(using, org_id)
        previous = CrmCommand.objects.using(using).select_for_update().filter(organization=organization, operation_key=operation_key).first()
        # The organization mutex serializes lead/pointer writers. Lock seed
        # leads with a current read: a plain pre-authorization SELECT would
        # establish an old MySQL RR snapshot for subsequent source checks.
        # Task feedback locks task -> actor; preserve that ordering below.
        task_ids = set(CrmLead.objects.using(using).select_for_update().filter(pk__in=[subject_id, (previous.result.get("lead_id") if previous else None)], organization=organization).values_list("next_task_id", flat=True))
        if command_type == "lead.take" and values.get("callback_task_id"):
            from pool_service.communication_models import WebsiteRequest
            task_ids.update(WebsiteRequest.objects.using(using).filter(
                callback_lead_id=subject_id, callback_lead__organization=organization,
                conversation__organization=organization, callback_task__organization=organization,
                callback_task_id=values["callback_task_id"]).values_list("callback_task_id", flat=True))
        if previous:
            task_ids.add(previous.result.get("task_id"))
            task_ids.update(CrmDealNextAction.objects.using(using).filter(
                deal_id__in=previous.result.get("deal_ids", []), organization=organization
            ).values_list("task_link__task_id", flat=True))
        tasks = {t.pk: t for t in ServiceTask.objects.using(using).select_for_update().filter(pk__in=task_ids).order_by("pk")}
        actor = _authorize_lead(using, actor_id, organization, command_type)
        lead = None
        if subject_id is not None:
            lead = CrmLead.objects.using(using).select_for_update().filter(pk=subject_id, organization=organization).first()
            if not lead:
                raise PermissionDenied("Lead unavailable.")
            _visible(using, actor, organization, lead)
            if command_type in {"lead.take", "lead.disposition", "lead.qualify", "lead.complete_customer"}:
                if lead.assignee_id not in {None, actor.pk}:
                    raise CommercialConflict("Обращение уже взял другой сотрудник.")
            elif lead.assignee_id != actor.pk:
                raise PermissionDenied("Only own leads may be changed.")
        if previous:
            if previous.actor_id != actor.pk or previous.command_type != command_type or previous.payload_hash != digest:
                raise CommercialConflict("Operation key was used with different content.")
            replay_lead = CrmLead.objects.using(using).select_for_update().get(pk=previous.result["lead_id"], organization=organization)
            _visible(using, actor, organization, replay_lead)
            if replay_lead.assignee_id != actor.pk and command_type not in {"lead.create", "lead.new_need"}:
                raise PermissionDenied("Lead ownership changed.")
            if command_type == "lead.transition" and values.get("result") in {"linked", "duplicate"}:
                _existing_target(using, actor, organization, replay_lead, values, replay=True)
            if command_type == "lead.disposition" and "target_deal_id" in values:
                _existing_target(using, actor, organization, replay_lead, {**values, "result": "linked"}, replay=True)
            if replay_lead.next_task_id and not safe_card_edit:
                _validate_task(using, replay_lead, tasks.get(replay_lead.next_task_id), actor)
                if replay_lead.next_task_id not in tasks:
                    raise PermissionDenied("Lead task unavailable.")
            if command_type in {"lead.disposition", "lead.complete_customer"}:
                recorded_task = tasks.get(previous.result.get("task_id"))
                if previous.result.get("task_id") and not recorded_task:
                    raise PermissionDenied("Recorded lead task unavailable.")
                if recorded_task and recorded_task.pk != replay_lead.next_task_id:
                    _validate_task(using, replay_lead, recorded_task, actor)
            from pool_service.services.crm_commercial_access import deals_for_user
            ids = previous.result.get("deal_ids", [])
            result_deals = list(deals_for_user(actor, organization).using(using).select_for_update().filter(pk__in=ids).order_by("pk"))
            if len(result_deals) != len(ids):
                raise PermissionDenied("Qualification result unavailable.")
            for deal in result_deals:
                deal.full_clean()
                pointer = CrmDealNextAction.objects.using(using).select_for_update().filter(deal=deal, organization=organization).first()
                if not pointer:
                    raise PermissionDenied("Qualification next action unavailable.")
                _validate_task_link(using, actor, deal, tasks.get(pointer.task_link.task_id))
            return dict(previous.result)
        if lead and lead.revision != expected_revision:
            raise CommercialConflict("Обращение уже изменено. Обновите карточку.")
        if lead and (lead.is_archived or lead.status == "closed" and lead.result == "spam") and command_type not in {"lead.disposition", "lead.qualify"}:
            raise ValidationError("Сначала явно восстановите лид из спама или удалённых.")
        before = lead.revision if lead else 0
        before_status = lead.status if lead else None
        before_owner = lead.assignee_id if lead else None
        before_archived = lead.is_archived if lead else False
        before_review = lead.needs_review if lead else False
        before_result = lead.result if lead else ""
        before_need = lead.need if lead else ""
        before_title = lead.title if lead else ""
        budget_fields = ("budget_kind", "budget_min", "budget_max", "currency")
        before_budget = {key: getattr(lead, key) for key in budget_fields} if lead else {}
        if command_type == "lead.disposition":
            before_column = lead_column(lead)
        task = tasks.get(lead.next_task_id) if lead else None
        if lead and not safe_card_edit:
            _validate_task(using, lead, task, actor)
        additional = {}
        lead_phone = ""
        if "source_phone_version" in values:
            # Recheck before taking the lead or changing its confirmed customer.
            from .crm_conversion_contacts import lead_phone_version
            from .crm_lead_access import source_metadata_many
            sources = source_metadata_many(user=actor, organization=organization, leads=[lead]).get(lead.pk, [])
            if not sources or lead_phone_version(sources[0]) != values["source_phone_version"]:
                raise CommercialConflict("Телефон обращения изменился. Обновите карточку перед сохранением.")
            lead_phone = sources[0]["phone"]
        if command_type in {"lead.create", "lead.new_need"}:
            old = lead
            threads = []
            if old:
                if old.status != "closed":
                    raise ValidationError("A new need can be split explicitly from a resolved lead.")
                threads = list(CrmLeadThread.objects.using(using).select_for_update().filter(lead=old, organization=organization).order_by("pk"))
                if not threads:
                    raise ValidationError("This lead has no communication thread to split.")
            lead = _new_lead(using, actor, organization, values, origin=(old.origin_lead or old) if old else None)
            task = lead.next_task
            for thread in threads:
                thread.lead = lead
                thread.save(using=using)
            if old:
                old.needs_review = False
                old.revision += 1
                old.save(using=using)
                additional["previous_lead_id"] = old.pk
            before, before_status = 0, None
        elif command_type == "lead.disposition":
            column = values["column"]
            if column not in {"unparsed", "working", "history", "failed", "spam", "deleted", "restore"}:
                raise ValidationError("Укажите допустимую колонку.")
            ranks = {"unparsed": 0, "working": 1, "history": 2, "failed": 2, "spam": 3, "deleted": 4}
            if (column in {"history", "failed", "spam", "deleted", "restore"} or ranks.get(column, -1) < ranks[lead_column(lead)]) and not values.get("reason"):
                raise ValidationError("Укажите комментарий к завершению или перемещению лида.")
            if lead.assignee_id is None:
                grant = resolve_crm_capabilities(actor.pk, organization.pk, using=using, lock=True)
                if not grant.take_leads:
                    raise PermissionDenied("Free lead claim requires take access.")
                if lead.status != "new" or lead.result:
                    raise ValidationError("Завершённый свободный лид нельзя назначить перемещением.")
                lead.assignee = actor
            spam = lead.status == "closed" and lead.result == "spam"
            if "target_deal_id" in values and (column != "restore" or lead.status == "closed" and not spam):
                raise ValidationError("Связь доступна только при восстановлении открытого лида или спама.")
            if column == "restore":
                if not lead.is_archived and not spam:
                    raise ValidationError("Лид уже восстановлен.")
                lead.is_archived = False
                if spam or lead.status != "closed":
                    from .crm_card_privacy import exclude_private_only_cards
                    from .crm_commercial_access import deal_object_scope
                    from .crm_communication_routing import active_deals, customer_deals
                    from .crm_lead_identity import lead_identity
                    candidates = customer_deals(active_deals(exclude_private_only_cards(
                        deal_object_scope(organization), organization, kind="deal")), lead_identity(lead))
                    if "target_deal_id" in values:
                        if not candidates.filter(pk=values["target_deal_id"]).exists():
                            raise ValidationError("Выберите активную сделку этого клиента.")
                        _existing_target(using, actor, organization, lead, {**values, "result": "linked"})
                        if not _terminal(task):
                            from pool_service.services.task_feedback import version_for
                            if values.get("expected_task_version") != version_for(task):
                                raise CommercialConflict("Следующий шаг уже изменён. Обновите карточку.")
                        _finish_next(using, actor, lead, task)
                        lead.status, lead.result, lead.follow_up_at = "closed", "linked", None
                        lead.reason, lead.needs_review = values["reason"], False
                    elif candidates.exists():
                        raise ValidationError("У клиента уже есть активная сделка. Выберите её при восстановлении.")
                if spam and "target_deal_id" not in values:
                    lead.status, lead.result, lead.follow_up_at = "new", "", None
                    lead.reason = values["reason"]
                if lead.status != "closed":
                    lead.needs_review = True
            elif column in {"history", "failed"}:
                if lead.is_archived or lead.status == "closed":
                    raise ValidationError("Сначала восстановите активный лид; завершённый результат сохраняется.")
                if not _terminal(task):
                    from pool_service.services.task_feedback import version_for
                    if values.get("expected_task_version") != version_for(task):
                        raise CommercialConflict("Следующий шаг уже изменён. Обновите карточку.")
                lead.status, lead.result, lead.follow_up_at = "closed", "lost" if column == "failed" else "no_deal", None
                lead.needs_review = False
                lead.reason = values["reason"]
                _finish_next(using, actor, lead, task)
            elif column == "deleted":
                if not _terminal(task):
                    from pool_service.services.task_feedback import version_for
                    if values.get("expected_task_version") != version_for(task):
                        raise CommercialConflict("Следующий шаг уже изменён. Обновите карточку.")
                if lead.is_archived:
                    raise ValidationError("Лид уже в удалённых.")
                lead.is_archived = True
                _finish_next(using, actor, lead, task)
            else:
                if lead.is_archived:
                    if spam and column != "spam":
                        raise ValidationError("Удалённый спам сначала возвращается в колонку «Спам».")
                    lead.is_archived = False
                if column == "spam":
                    if spam and before_archived:
                        pass
                    elif lead.status == "closed":
                        raise ValidationError("Завершённый результат не меняется перемещением в спам.")
                    if not _terminal(task):
                        from pool_service.services.task_feedback import version_for
                        if values.get("expected_task_version") != version_for(task):
                            raise CommercialConflict("Следующий шаг уже изменён. Обновите карточку.")
                    lead.status, lead.result, lead.reason = "closed", "spam", values["reason"]
                    lead.follow_up_at = None
                    _finish_next(using, actor, lead, task)
                else:
                    # Only an explicit spam restoration may reopen a final result.
                    # Historical tasks stay cancelled; Work needs a new next step.
                    if spam:
                        lead.status, lead.result, lead.follow_up_at = "new", "", None
                        lead.reason = values.get("reason", "")
                    if column == "working":
                        if lead.status == "closed":
                            raise ValidationError("Завершённая работа не открывается перемещением. Создайте новую потребность явно.")
                        if "next_action" in values:
                            task = _set_next(using, actor, lead, task, values["next_action"], values.get("expected_task_version"))
                        if _terminal(task) or task.due_at is None:
                            raise ValidationError("Для работы укажите реальный следующий шаг и срок.")
                        if lead.status == "new":
                            lead.status = "working"
                        elif lead.status in {"waiting", "deferred"}:
                            lead.follow_up_at = task.due_at
                    else:
                        lead.needs_review = True
            if column != "working" and "next_action" in values:
                raise ValidationError("Следующий шаг задаётся только при перемещении в работу.")
            lead.revision += 1
        elif command_type == "lead.take":
            if lead.assignee_id is not None or lead.status != "new" or lead.result:
                raise CommercialConflict("Обращение уже назначено или обработано.")
            lead.assignee, lead.status = actor, "working"
            if "callback_task_id" in values:
                from .site_callbacks import adopt_callback
                task = adopt_callback(lead, tasks.get(values["callback_task_id"]), actor)
                lead.needs_review = False
            else:
                task = create_lead_next_task(using, actor, lead, values["next_action"])
            lead.revision += 1
        elif command_type == "lead.acknowledge":
            if lead.status != "closed" or not lead.needs_review:
                raise ValidationError("Only new activity on a resolved lead can be acknowledged.")
            lead.revision += 1
        elif command_type == "lead.comment":
            lead.revision += 1
        elif command_type == "lead.edit":
            if lead.status == "closed":
                raise ValidationError("Resolved lead qualification is read-only.")
            if set(values) == {"expected_task_version"}:
                raise ValidationError("No lead changes supplied.")
            _write_fields(using, lead, values)
            if "next_action" in values:
                task = _set_next(using, actor, lead, task, values["next_action"], values.get("expected_task_version"))
            if not safe_card_edit and (_terminal(task) or task.due_at is None):
                raise ValidationError("An active lead requires a next action with a date.")
            if not safe_card_edit and task.client_id != lead.client_id:
                task.client_id = lead.client_id
                task.save(update_fields=["client", "updated_at"])
            lead.revision += 1
        elif command_type == "lead.transition":
            if lead.status == "closed":
                raise ValidationError("Resolved leads cannot be reopened implicitly.")
            target = values["status"]
            if target not in ACTIVE_STATES | {"closed"} or target == lead.status:
                raise ValidationError("Lead transition unavailable.")
            reason = values.get("reason", "")
            if target == "closed":
                if values.get("result") not in CLOSE_RESULTS:
                    raise ValidationError("Select an explicit lead result.")
                if values["result"] == "no_deal" and not reason:
                    raise ValidationError("Closing without a deal requires a reason.")
                if {"next_action", "follow_up_at", "expected_task_version"} & set(values):
                    raise ValidationError("Resolved lead cannot schedule a next action.")
                _existing_target(using, actor, organization, lead, values)
                lead.result = values["result"]
                lead.follow_up_at = None
                _finish_next(using, actor, lead, task)
            else:
                if {"result", "target_deal_id", "target_lead_id"} & set(values):
                    raise ValidationError("Active leads cannot have a final result.")
                if target in {"waiting", "deferred"}:
                    if not reason or not values.get("follow_up_at"):
                        raise ValidationError("Waiting requires a reason and check date.")
                    follow = values["follow_up_at"]
                    next_values = values.get("next_action") or {"title": task.title if task else "Проверить ожидание", "due_at": follow}
                    if next_values["due_at"] != follow:
                        raise ValidationError("Next action must match the waiting check date.")
                    task = _set_next(using, actor, lead, task, next_values, values.get("expected_task_version"))
                    lead.follow_up_at = parse_datetime(follow)
                else:
                    if before_status == "qualifying" and target == "working" and not reason:
                        raise ValidationError("A backward transition requires a reason.")
                    if "next_action" in values:
                        task = _set_next(using, actor, lead, task, values["next_action"], values.get("expected_task_version"))
                    lead.follow_up_at = None
                if _terminal(task) or task.due_at is None:
                    raise ValidationError("An active lead requires a next action with a date.")
            lead.status, lead.reason = target, reason
            lead.revision += 1
        elif command_type == "lead.complete_customer":
            if lead.status not in ACTIVE_STATES | {"new"} or lead.result:
                raise ValidationError("Контакт и компанию можно сохранить только из незавершённого лида.")
            if lead.assignee_id is None:
                grant = resolve_crm_capabilities(actor.pk, organization.pk, using=using, lock=True)
                if not grant.take_leads or lead.status != "new":
                    raise PermissionDenied("Free lead completion requires take access.")
                lead.assignee = actor
            if not _terminal(task):
                from pool_service.services.task_feedback import version_for
                if values.get("expected_task_version") != version_for(task):
                    raise CommercialConflict("Следующий шаг изменён. Обновите карточку перед завершением лида.")
            from .crm_conversion_contacts import resolve_conversion_customer
            lead.client, lead.contact = resolve_conversion_customer(using, actor, organization, values["customer"])
            if lead_phone:
                from .crm_conversion_contacts import save_unsaved_lead_phone
                save_unsaved_lead_phone(using, actor, lead.contact or lead.client, lead_phone)
            lead.identity_origin = "manual"
            _finish_next(using, actor, lead, task)
            # Retain task provenance and its original client. A closed lead has
            # no current reminder, even if its confirmed customer has changed.
            if task:
                additional["task_id"] = task.pk
            lead.next_task = None
            lead.status, lead.result = "closed", "customer_saved"
            lead.reason = values.get("reason") or "Контакт или компания сохранены без создания сделки."
            lead.follow_up_at = None
            lead.revision += 1
        else:
            if command_type == "lead.qualify" and (lead.status not in ACTIVE_STATES | {"new"} or lead.result):
                raise ValidationError("Only active leads can be qualified.")
            if command_type == "lead.add_deal" and not (lead.status == "closed" and lead.result == "qualified"):
                raise ValidationError("Additional deals require an already qualified lead.")
            if command_type == "lead.qualify":
                if lead.is_archived:
                    grant = resolve_crm_capabilities(actor.pk, organization.pk, using=using, lock=True)
                    if not grant.transition_own_leads:
                        raise PermissionDenied("Restoring a deleted lead requires transition access.")
                if lead.assignee_id is None:
                    grant = resolve_crm_capabilities(actor.pk, organization.pk, using=using, lock=True)
                    if not grant.take_leads or lead.status != "new":
                        raise PermissionDenied("Free lead conversion requires take access.")
                    lead.assignee = actor
                if "need" in values and values["need"] != lead.need:
                    grant = resolve_crm_capabilities(actor.pk, organization.pk, using=using, lock=True)
                    if not grant.edit_own_leads:
                        raise PermissionDenied("Changing the need requires lead edit access.")
                    lead.need = values["need"]
                lead.is_archived = False
            if not lead.need.strip():
                raise ValidationError("Clarify the need before qualification.")
            lead.status, lead.result = "closed", "qualified"
            lead.reason = values.get("reason", "")
            lead.follow_up_at = None
            transfer = any(row.get("reuse_next_action") for row in values["deals"])
            if transfer:
                if command_type != "lead.qualify" or len(values["deals"]) != 1 or _terminal(task): raise ValidationError("Only one deal may receive the current open step.")
                from pool_service.services.task_feedback import version_for
                if not task.is_editable or task.status == ServiceTask.STATUS_WAITING or values.get("expected_task_version") != version_for(task): raise CommercialConflict("Следующий шаг изменён или ожидает. Обновите карточку.")
                _validate_task(using, lead, task, actor)
                if values["deals"][0]["next_action"]["title"] != task.title or parse_datetime(values["deals"][0]["next_action"]["due_at"]) != task.due_at:
                    raise ValidationError("При передаче сохраняется текущий шаг. Измените его в карточке лида до конвертации.")
                additional["transferred_task_id"] = task.pk
                lead.next_task = None
            else:
                _finish_next(using, actor, lead, task)
            lead.revision += 1
        if command_type != "lead.comment" and (command_type != "lead.disposition" or values["column"] in {"working", "history"}):
            lead.needs_review = False
        lead.save(using=using)
        if (command_type in {"lead.create", "lead.new_need"}
                or command_type == "lead.edit" and {"client_id", "contact_id"} & set(values)
                or before_status == "closed" or before_archived):
            from .crm_lead_identity import ensure_single_active_lead
            ensure_single_active_lead(lead, using=using)
        command = CrmCommand.objects.using(using).create(organization=organization, actor=actor,
            operation_key=operation_key, command_type=command_type, payload_hash=digest)
        if "previous_lead_id" in additional:
            CrmEvent.objects.using(using).create(organization=organization, lead=old, command=command,
                actor=actor, event_type="lead.new_need", safe_diff={
                    "revision": {"before": old.revision - 1, "after": old.revision}})
        if command_type in {"lead.qualify", "lead.add_deal"}:
            ids = []
            phone_targets = {}
            for row in values["deals"]:
                if row.get("customer"):
                    from .crm_conversion_contacts import resolve_conversion_customer
                    client, contact = resolve_conversion_customer(using, actor, organization, row["customer"])
                elif row.get("new_contact"):
                    from .crm_conversion_contacts import create_conversion_contact
                    client, contact = create_conversion_contact(using, actor, organization, row["new_contact"], return_pair=True)
                else:
                    client = _client(using, org_id, row.get("client_id", lead.client_id))
                    contact = client if client and client.client_type == 'private' else (
                        _client(using, org_id, lead.contact_id) if client and client.pk == lead.client_id else None)
                if client is None:
                    raise ValidationError("A qualified deal requires a client or preliminary client.")
                pipeline = CrmPipeline.objects.using(using).select_for_update().filter(pk=row["pipeline_id"], organization=organization, is_active=True).first()
                order = PREPARATORY_STAGES.get(pipeline.code, ()) if pipeline else ()
                stage = CrmStage.objects.using(using).select_for_update().filter(pipeline=pipeline, code=order[0] if order else "", is_active=True).first()
                if not pipeline or not stage:
                    raise ValidationError("Deal pipeline unavailable.")
                from .crm_assignments import assignment_recipient
                responsible = assignment_recipient(using, organization, row["responsible_id"], 'deal', source_lead=lead) if "responsible_id" in row else actor
                if row.get('reuse_next_action') and responsible.pk != task.primary_responsible_id:
                    from .crm_assignments import _transfer_task
                    _transfer_task(lead, task, actor, responsible, values.get('expected_task_version'))
                deal = CrmDeal(organization=organization, client=client, contact=contact,
                    pipeline=pipeline, stage=stage, manager=responsible, title=row["title"], revision=1)
                _set_card_fields(deal, row.get("card_fields", {}), {})
                from .crm_deal_objects import validate_deal_object
                validate_deal_object(using, actor, deal)
                deal.save(using=using)
                CrmLeadDealLink.objects.using(using).create(organization=organization, lead=lead, deal=deal, command=command,
                    kind="qualification" if command_type == "lead.qualify" else "additional")
                if row.get("reuse_next_action"):
                    command.result = {"transferred_task_id": task.pk}
                    command.save(using=using, update_fields=["result"])
                    task.client = client
                    task.payload_json = {**task.payload_json, "crm_deal": {"deal_id": deal.pk}}
                    task.save(using=using, update_fields=["client", "payload_json", "updated_at"])
                    link = CrmDealTaskLink.objects.using(using).create(organization=organization,deal=deal,task=task,created_by=actor)
                    next_task = task
                    ServiceTaskChange.objects.using(using).create(task=task,changed_by=actor,action=ServiceTaskChange.ACTION_UPDATED,field_name="crm_lead_step_transferred")
                else:
                    next_task, link = _new_next_task(using, actor, deal, row["next_action"], responsible=responsible)
                call_id = _single_source_call_id(using, lead)
                if call_id:
                    next_task.payload_json = {**next_task.payload_json, "source_call_id": call_id}
                    next_task.save(update_fields=["payload_json", "updated_at"])
                CrmDealNextAction.objects.using(using).create(organization=organization, deal=deal, task_link=link)

                CrmEvent.objects.using(using).create(organization=organization, deal=deal, command=command,
                    actor=actor, event_type="deal.create", safe_diff={"revision": {"before": 0, "after": 1},
                        "manager_id": {"before": None, "after": responsible.pk}})
                ids.append(deal.pk)
                if lead_phone:
                    # An implicit inherited customer gives no confirmation for a phone write.
                    recipient = (contact or client) if "customer" in row or "new_contact" in row else (
                        client if "client_id" in row else None)
                    phone_targets[recipient.pk if recipient else None] = recipient
            if len(phone_targets) == 1 and None not in phone_targets:
                from .crm_conversion_contacts import save_unsaved_lead_phone
                save_unsaved_lead_phone(using, actor, next(iter(phone_targets.values())), lead_phone)
            # A single conversion keeps the exact confirmed customer on the lead
            # as well. Multi-deal conversion retains the original lead identity.
            if command_type == 'lead.qualify' and len(values['deals']) == 1:
                lead.client, lead.contact = client, contact
                lead.identity_origin = "manual"
                lead.save(using=using, update_fields=['client', 'contact', 'identity_origin'])
            additional["deal_ids"] = ids
        if command_type == "lead.transition" and lead.result == "duplicate":
            # Explicit confirmation only. Preserve immutable source evidence on
            # the original card; subsequent revisions/messages use this pointer.
            target = lead.duplicate_of
            for thread in CrmLeadThread.objects.using(using).select_for_update().filter(organization=organization, lead=lead).order_by("pk"):
                thread.lead = target
                thread.save(using=using)
            old_revision = target.revision
            # The user explicitly chose this card as the continuation target;
            # different source contacts must not replace its selected identity.
            target.identity_origin = "manual"
            target.revision += 1
            target.needs_review = True
            if lead.last_activity_at and (not target.last_activity_at or lead.last_activity_at > target.last_activity_at):
                target.last_activity_at = lead.last_activity_at
            target.save(using=using)
            CrmEvent.objects.using(using).create(organization=organization, lead=target, command=command,
                actor=actor, event_type="lead.continuation", safe_diff={
                    "revision": {"before": old_revision, "after": target.revision}})
        if (command_type == "lead.transition" and lead.result == "linked"
                or command_type == "lead.disposition" and "target_deal_id" in values):
            CrmLeadDealLink.objects.using(using).create(organization=organization, lead=lead, deal=lead.linked_deal,
                command=command, kind="existing")
        diff = {"revision": {"before": before, "after": lead.revision}}
        if before_status is not None:
            diff["status"] = {"before": before_status, "after": lead.status}
        if command_type in {"lead.create", "lead.new_need", "lead.take"}:
            diff["assignee_id"] = {"before": None, "after": lead.assignee_id}
        if command_type == "lead.qualify":
            diff["is_archived"] = {"before": before_archived, "after": lead.is_archived}
            diff["assignee_id"] = {"before": before_owner, "after": lead.assignee_id}
            diff["need_changed"] = {"before": False, "after": lead.need != before_need}
        if command_type == "lead.complete_customer":
            diff["result"] = {"before": before_result, "after": lead.result}
            diff["assignee_id"] = {"before": before_owner, "after": lead.assignee_id}
            diff["needs_review"] = {"before": before_review, "after": lead.needs_review}
            diff["next_action_changed"] = {"before": False, "after": bool(task)}
        if command_type == "lead.disposition":
            diff["column"] = {"before": before_column, "after": lead_column(lead)}
            diff["result"] = {"before": before_result, "after": lead.result}
            diff["needs_review"] = {"before": before_review, "after": lead.needs_review}
            diff["is_archived"] = {"before": before_archived, "after": lead.is_archived}
            diff["assignee_id"] = {"before": before_owner, "after": lead.assignee_id}
        if "next_action" in values:
            diff["next_action_changed"] = {"before": False, "after": True}
        if command_type == "lead.edit":
            for field, old in (("need", before_need), ("title", before_title)):
                if getattr(lead, field) != old:
                    diff[field + "_changed"] = {"before": False, "after": True}
            for field in budget_fields:
                old, new = before_budget[field], getattr(lead, field)
                if old != new:
                    canonical = lambda value: format(Decimal(value), ".2f") if field in {"budget_min", "budget_max"} and value is not None else value
                    diff[field] = {"before": canonical(old), "after": canonical(new)}
        event = CrmEvent.objects.using(using).create(organization=organization, lead=lead, command=command,
            actor=actor, event_type=command_type, safe_diff=diff, reason=(lead.reason if command_type == "lead.complete_customer" or command_type == "lead.disposition" and values["column"] == "history" else values.get("reason", "")))
        if command_type == "lead.comment":
            from pool_service.crm_commercial_models import CrmCardComment
            CrmCardComment.objects.using(using).create(event=event, body=values["body"])
        assigned = diff.get('assignee_id', {})
        if any(diff.get(key, {}).get("before") != diff.get(key, {}).get("after")
               for key in ("assignee_id", "status", "is_archived")):
            from .site_callbacks import sync_callback_responsibles
            sync_callback_responsibles(lead)
        if command_type != "lead.qualify" and assigned.get('after') is not None and assigned.get('after') != assigned.get('before'):
            from .crm_assignment_notifications import notify_assignment
            notify_assignment(event, lead.assignee)
        result = {"lead_id": lead.pk, "event_id": event.pk, "revision": lead.revision, **additional}
        if lead.next_task_id:
            result["task_id"] = lead.next_task_id
        command.result = result
        command.save(using=using, update_fields=["result"])
        return dict(result)
