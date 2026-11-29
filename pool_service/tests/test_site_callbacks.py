from uuid import uuid4

from django.test import TestCase
from django.urls import reverse

from pool_service.communication_models import CommunicationAccess, CommunicationChannel, WebsiteRequest
from pool_service.communication_views import _dialog_scope
from pool_service.crm_commercial_models import CrmLead, CrmLeadSource
from pool_service.models import Notification, ServiceTask
from pool_service.services.customer_reminders import work_items
from pool_service.services.crm_lead_access import can_read_lead, source_metadata
from pool_service.tests.test_crm_lead_intake import LeadIntakeFixture


class SiteCallbackTests(LeadIntakeFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.channel.kind = CommunicationChannel.KIND_SITE_CALLBACK
        self.channel.save()
        self.connection.set_api_token("synthetic-form-credential")
        self.connection.save()
        self.url = reverse("site_callback_create", args=[self.connection.public_id])
        self.data = dict(request_id=str(uuid4()), name="Synthetic", phone="+1 202 555 0135",
                         page="/contact/", service="Консультация", email="fixture@example.test")

    def send(self, data=None):
        return self.client.post(self.url, data or self.data, content_type="application/json",
                                HTTP_AUTHORIZATION="Bearer synthetic-form-credential")

    def test_receipt_task_notification_and_replay(self):
        self.assertEqual(self.send().status_code, 201)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(self.send(dict(self.data, name="Other")).status_code, 409)
        self.deliver()
        lead = CrmLead.objects.get()
        task = ServiceTask.objects.get()
        self.assertEqual(lead.status, "new")
        self.assertEqual(task.title, "Перезвонить")
        self.assertEqual(list(task.responsibles.all()), [self.user])
        self.assertFalse(_dialog_scope(self.org).exists())
        self.assertFalse(Notification.objects.filter(kind="communication").exists())
        self.assertEqual(Notification.objects.filter(user=self.user, kind="task_assignment").count(), 1)
        notice = Notification.objects.get(user=self.user, kind="task_assignment")
        self.assertEqual(notice.action_url, reverse("crm_live_leads") + f"?org_id={self.org.pk}&lead={lead.pk}")
        self.assertEqual(WebsiteRequest.objects.get().callback_lead_id, lead.pk)
        self.client.force_login(self.user)
        card = self.client.get(reverse("crm_live_lead_detail", args=[lead.pk]), {"org_id": self.org.pk})
        self.assertEqual(card.status_code, 200)
        self.assertEqual(card.json()["lead"]["callbacks"][0]["url"], reverse("task_edit", args=[task.pk]))
        self.client.logout()
        self.notify.assert_not_called()
        self.assertTrue(can_read_lead(self.user, self.org, lead))
        self.assertEqual(source_metadata(user=self.user, organization=self.org, lead=lead)[0]["url"], "")
        self.assertEqual([(w.kind, w.marker) for w in work_items(self.org)], [("callback", task.pk)])
        lead.assignee = self.user
        lead.status = "working"
        lead.needs_review = False
        lead.save()
        self.assertEqual(self.send(dict(self.data, request_id=str(uuid4()))).status_code, 201)
        self.deliver()
        self.assertEqual(CrmLead.objects.count(), 1)
        self.assertEqual(CrmLeadSource.objects.count(), 2)
        lead.refresh_from_db()
        self.assertFalse(lead.needs_review)
        self.assertEqual(lead.status, "working")
        self.assertEqual(WebsiteRequest.objects.filter(callback_task=task).count(), 2)
        self.assertEqual(Notification.objects.filter(user=self.user, kind="task_assignment").count(), 2)
        self.assertEqual(ServiceTask.objects.count(), 1)
        task.refresh_from_db()
        self.assertEqual(task.primary_responsible_id, self.user.pk)
        task.status = ServiceTask.STATUS_DONE
        task.save()
        self.assertNotIn("callback", [w.kind for w in work_items(self.org)])
        self.assertEqual(self.send(dict(self.data, request_id=str(uuid4()))).status_code, 201)
        self.deliver()
        self.assertEqual(ServiceTask.objects.count(), 2)

    def test_validation_and_scoped_credentials(self):
        self.assertEqual(self.client.post(self.url, self.data, content_type="application/json").status_code, 401)
        self.assertEqual(self.send(dict(self.data, phone="missing")).status_code, 400)
        self.assertEqual(self.send(dict(self.data, page="//example.test")).status_code, 400)
        shop = reverse("website_request_create", args=[self.connection.public_id])
        self.assertEqual(self.client.post(shop, self.data, content_type="application/json",
            HTTP_AUTHORIZATION="Bearer synthetic-form-credential").status_code, 404)
        self.assertFalse(WebsiteRequest.objects.exists())

    def test_lead_access_does_not_require_chat_permission(self):
        CommunicationAccess.objects.filter(user=self.user, organization=self.org).update(can_view_conversations=False)
        self.assertEqual(self.send().status_code, 201)
        self.deliver()
        lead = CrmLead.objects.get()
        self.assertTrue(can_read_lead(self.user, self.org, lead))
        self.assertEqual(len(source_metadata(user=self.user, organization=self.org, lead=lead)), 1)
        self.assertEqual(Notification.objects.filter(user=self.user, kind="task_assignment").count(), 1)

    def test_taking_callback_reuses_native_task_and_keeps_source_visible(self):
        from pool_service.services.crm_lead_commands import execute_lead_command
        from pool_service.crm_commercial_models import CrmLeadTaskLink
        self.assertEqual(self.send(dict(self.data, email="fixture..person@example.test")).status_code, 201)
        self.deliver()
        lead, task = CrmLead.objects.get(), ServiceTask.objects.get()
        args = dict(actor=self.user, organization=self.org, operation_key=str(uuid4()), command_type="lead.take",
                    subject_id=lead.pk, expected_revision=lead.revision, changes={"callback_task_id": task.pk})
        execute_lead_command(**args)
        execute_lead_command(**args)
        lead.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual(lead.assignee_id, self.user.pk)
        self.assertEqual(lead.next_task_id, task.pk)
        self.assertFalse(lead.needs_review)
        self.assertEqual(task.primary_responsible_id, self.user.pk)
        self.assertEqual(ServiceTask.objects.count(), 1)
        self.assertEqual(CrmLeadTaskLink.objects.get().task_id, task.pk)
        self.assertIn("callback", [w.kind for w in work_items(self.org)])

    def test_anonymous_name_is_only_request_evidence(self):
        from pool_service.client_crm_models import ClientCRMProfile
        from pool_service.models import Client
        person = Client.objects.create(organization=self.org, client_type="private",
                                       name="Directory fixture", phone=self.data["phone"])
        ClientCRMProfile.objects.create(client=person, source=ClientCRMProfile.SOURCE_COMMUNICATIONS,
            is_preliminary=True, communication_data={"applied_name": person.name, "name_source": "provider"})
        self.assertEqual(self.send().status_code, 201)
        self.deliver()
        person.refresh_from_db()
        self.assertEqual(person.name, "Directory fixture")
        self.assertEqual(CrmLead.objects.get().contact_id, person.pk)
