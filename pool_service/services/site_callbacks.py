"""Callback work lives on the lead. WebsiteRequest is the immutable form receipt."""
from urllib.parse import urlencode

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from pool_service.communication_models import CommunicationChannel, WebsiteRequest
from pool_service.models import ServiceTask
from .crm_lead_access import can_read_lead
from .crm_lead_identity import is_active
from .customer_reminder_calendar import working_deadline
from .notifications import notify_users


def pending_requests(organization):
    return WebsiteRequest.objects.filter(
        conversation__organization=organization,
        conversation__connection__channel__organization=organization,
        conversation__connection__channel__kind=CommunicationChannel.KIND_SITE_CALLBACK,
        callback_lead__organization=organization, callback_task__organization=organization,
        callback_task__is_archived=False, callback_task__commercial_deal_link__isnull=True,
    ).exclude(callback_task__status__in=(ServiceTask.STATUS_DONE, ServiceTask.STATUS_CANCELLED))


def open_callback_tasks(lead):
    ids = pending_requests(lead.organization).filter(callback_lead=lead).values("callback_task_id")
    return ServiceTask.objects.filter(organization_id=lead.organization_id, pk__in=ids)


def _recipients(lead):
    from .customer_reminders import eligible_users
    users = eligible_users(lead.organization)
    if lead.assignee_id:
        assignee = users.filter(pk=lead.assignee_id).first()
        if assignee and can_read_lead(assignee, lead.organization, lead):
            return [assignee]
    candidates = users.filter(organizationaccess__organization_id=lead.organization_id,
                              organizationaccess__role="manager")
    recipients = [user for user in candidates.distinct() if can_read_lead(user, lead.organization, lead)]
    if recipients:
        return recipients
    owners = users.filter(organizationaccess__organization_id=lead.organization_id, organizationaccess__role="owner")
    return [user for user in owners.distinct() if can_read_lead(user, lead.organization, lead)]


def callback_url(lead):
    return reverse("crm_live_leads") + "?" + urlencode({"org_id": lead.organization_id, "lead": lead.pk})


def _push_callback(receipt_id, recipient_ids):
    receipt = WebsiteRequest.objects.select_related("callback_lead__organization", "callback_task").filter(pk=receipt_id).first()
    if not receipt or not receipt.callback_lead_id:
        return
    lead = receipt.callback_lead
    if not is_active(lead) or not open_callback_tasks(lead).filter(pk=receipt.callback_task_id).exists():
        return
    users = [user for user in _recipients(lead) if user.pk in recipient_ids]
    notify_users(users, organization=lead.organization, title="Заявка с основного сайта",
                 message=f"Перезвонить по заявке в лиде №{lead.pk}.", action_url=callback_url(lead),
                 kind="task_assignment", send_in_app=False, send_push=True)


def adopt_callback(lead, task, actor):
    from django.core.exceptions import ValidationError
    from pool_service.crm_commercial_models import CrmLeadTaskLink
    from .task_feedback_permissions import lock_feedback_actor
    if (not task or lead.next_task_id or not open_callback_tasks(lead).filter(pk=task.pk).exists()
            or not task.due_at or task.source_type != ServiceTask.SOURCE_SYSTEM
            or task.task_type != ServiceTask.TYPE_CRM_FOLLOWUP
            or CrmLeadTaskLink.objects.filter(task=task).exists()):
        raise ValidationError("Задача обратного звонка изменилась. Обновите карточку.")
    lock_feedback_actor(task, actor)
    task.client_id = lead.client_id
    task.primary_responsible = actor
    task.payload_json = {**task.payload_json, "crm_lead": {"lead_id": lead.pk}}
    task.save(update_fields=["client", "primary_responsible", "payload_json", "updated_at"])
    task.responsibles.set([actor])
    CrmLeadTaskLink.objects.create(organization_id=lead.organization_id, lead=lead, task=task, created_by=actor)
    lead.next_task = task
    return task


def sync_callback_responsibles(lead):
    tasks = list(open_callback_tasks(lead).select_for_update())
    if not tasks:
        return
    if not is_active(lead):
        ServiceTask.objects.filter(pk__in=[task.pk for task in tasks]).update(
            status=ServiceTask.STATUS_CANCELLED, updated_at=timezone.now())
        return
    recipients = _recipients(lead)
    for task in tasks:
        task.primary_responsible_id = lead.assignee_id if lead.assignee_id in {u.pk for u in recipients} else None
        task.save(update_fields=["primary_responsible", "updated_at"])
        task.responsibles.set(recipients)


def record_callback(lead, receipt):
    if receipt.callback_lead_id:
        return
    if receipt.conversation.organization_id != lead.organization_id:
        raise ValueError("callback_organization_mismatch")
    recipients = _recipients(lead)
    task = open_callback_tasks(lead).select_for_update().order_by("pk").first()
    primary_id = lead.assignee_id if lead.assignee_id in {u.pk for u in recipients} else None
    if not task:
        due = working_deadline(receipt.submitted_at, 5)
        task = ServiceTask.objects.create(
            organization=lead.organization, title="Перезвонить", description=f"Заявка с сайта · лид №{lead.pk}",
            start_date=due.date(), start_time=due.time(), due_at=due, auto_created=True,
            source_type=ServiceTask.SOURCE_SYSTEM, task_type=ServiceTask.TYPE_CRM_FOLLOWUP,
            visibility=ServiceTask.VISIBILITY_PRIVATE,
            primary_responsible_id=primary_id,
        )
    elif task.primary_responsible_id != primary_id:
        task.primary_responsible_id = primary_id
        task.save(update_fields=["primary_responsible", "updated_at"])
    task.responsibles.set(recipients)
    receipt.callback_lead, receipt.callback_task = lead, task
    receipt.save(update_fields=["callback_lead", "callback_task"])
    notify_users(recipients, organization=lead.organization, title="Заявка с основного сайта",
                 message=f"Перезвонить по заявке в лиде №{lead.pk}.", action_url=callback_url(lead),
                 kind="task_assignment", dedupe_key=f"site-callback:{receipt.pk}", send_push=False)
    if recipients:
        ids = tuple(user.pk for user in recipients)
        transaction.on_commit(lambda: _push_callback(receipt.pk, ids), robust=True)
