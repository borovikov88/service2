import base64
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from django.db import close_old_connections, connections, transaction
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from pool_service.client_crm_models import ClientCompanyLink
from pool_service.crm_commercial_models import CrmCardComment, CrmCommand, CrmDeal, CrmLead
from pool_service.crm_mcp_tools import dispatch
from pool_service.finance_mcp_auth import CHATGPT_CLIENT_ID_METADATA_URL, CRM_WRITE_SCOPE, FINANCE_READ_SCOPE, authenticate_bearer_header
from pool_service.finance_mcp_views import MCP_PROTOCOL_VERSION
from pool_service.models import (
    Client, FinanceMcpAuditEvent, FinanceMcpClient, FinanceMcpGrant, FinanceMcpPrincipal,
    FinanceMcpPrincipalOrganization, Organization, OrganizationAccess, ServiceTask,
)
from pool_service.tests.test_crm_live_pilot_commands import PilotFixture
from pool_service.tests.test_finance_mcp import MCP_SETTINGS


class Service2CrmMcpFixture(PilotFixture):
    def setUp(self):
        super().setUp()
        self.org.paid_until = timezone.now() + timedelta(days=30)
        self.org.save(update_fields=["paid_until"])
        self.grant.view_leads = self.grant.create_own_leads = self.grant.edit_own_leads = True
        self.grant.save(update_fields=["view_leads", "create_own_leads", "edit_own_leads"])
        self.principal = FinanceMcpPrincipal.objects.create(subject="synthetic-crm", display_name="Test")
        FinanceMcpPrincipalOrganization.objects.create(principal=self.principal, organization=self.org)
        self.foreign = Organization.objects.create(name="Hidden tenant")
        self.callback = "https://chatgpt.com/connector_platform_oauth_redirect"
        self.client_record_oauth = FinanceMcpClient.objects.create(client_id=CHATGPT_CLIENT_ID_METADATA_URL,
            display_name="Service2", principal=self.principal, redirect_uris=[self.callback],
            client_metadata_sha256="b" * 64, client_metadata_verified_at=timezone.now())
        self.action = {"title": "Уточнить условия", "due_at": "2027-01-11T09:00:00+07:00"}

    def consent(self, scopes, decision="approve"):
        verifier = "x" * 43
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = dict(response_type="code", client_id=CHATGPT_CLIENT_ID_METADATA_URL, redirect_uri=self.callback,
            state="test-state", scope=scopes, code_challenge_method="S256", code_challenge=challenge,
            resource=MCP_SETTINGS["ADVISOR_FINANCE_MCP_RESOURCE_URL"])
        self.client.force_login(self.user)
        url = reverse("finance_mcp_authorize")
        preview = self.client.get(url, params)
        self.assertEqual(preview.status_code, 200, preview.content)
        params = preview.context["oauth_params"]
        approval = self.client.post(url, {**params, "decision": decision})
        code = parse_qs(urlsplit(approval["Location"]).query)["code"][0]
        response = self.token_exchange({
            "grant_type": "authorization_code", "code": code, "client_id": params["client_id"],
            "resource": params["resource"], "redirect_uri": self.callback, "code_verifier": verifier})
        self.assertEqual(response.status_code, 200, response.content)
        return preview, response.json()

    def token_exchange(self, params):
        return self.client.post(reverse("finance_mcp_token"), urlencode(params),
                                content_type="application/x-www-form-urlencoded")

    def rpc(self, token, method, params):
        return self.client.post(reverse("finance_mcp"), json.dumps({"jsonrpc": "2.0", "id": 8,
            "method": method, "params": params}), content_type="application/json",
            HTTP_ACCEPT="application/json", HTTP_MCP_PROTOCOL_VERSION=MCP_PROTOCOL_VERSION,
            HTTP_AUTHORIZATION="Bearer " + token)

    def call(self, token, name, **args):
        return self.rpc(token, "tools/call", {"name": name, "arguments": args})

    def result(self, token, name, **args):
        response = self.call(token, name, **args)
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()["result"]
        self.assertFalse(payload["isError"], payload)
        return payload["structuredContent"]


@override_settings(**MCP_SETTINGS)
class Service2CrmMcpTests(Service2CrmMcpFixture, TestCase):
    def test_existing_read_grants_keep_financial_tools_and_cannot_upgrade_by_refresh(self):
        self.member.role = "owner"
        self.member.save(update_fields=["role"])
        _, granted = self.consent("finance.read offline_access")
        token = granted["access_token"]
        tools = self.rpc(token, "tools/list", {}).json()["result"]["tools"]
        self.assertTrue(all(tool["annotations"]["readOnlyHint"] for tool in tools))
        denied = self.call(token, "create_crm_contact", organization_id=self.org.pk)
        self.assertEqual(denied.status_code, 403)
        self.assertIn('scope="crm.write"', denied["WWW-Authenticate"])
        upgrade = self.token_exchange({"grant_type": "refresh_token", "scope": "crm.write offline_access",
            "refresh_token": granted["refresh_token"], "client_id": CHATGPT_CLIENT_ID_METADATA_URL,
            "resource": MCP_SETTINGS["ADVISOR_FINANCE_MCP_RESOURCE_URL"]})
        self.assertEqual(upgrade.json()["error"], "invalid_scope")
        preview, read_only = self.consent("finance.read crm.write", decision="finance_only")
        self.assertContains(preview, "Работа с CRM")
        self.assertEqual(read_only["scope"], FINANCE_READ_SCOPE)
        _, crm_only = self.consent("finance.read crm.write offline_access", decision="crm_only")
        refresh_params = {"grant_type": "refresh_token", "client_id": CHATGPT_CLIENT_ID_METADATA_URL,
            "refresh_token": crm_only["refresh_token"], "resource": MCP_SETTINGS["ADVISOR_FINANCE_MCP_RESOURCE_URL"]}
        self.assertEqual(self.token_exchange({**refresh_params, "scope": "finance.read offline_access"}).json()["error"], "invalid_scope")
        refreshed = self.token_exchange(refresh_params).json()
        self.assertEqual(set(refreshed["scope"].split()), {CRM_WRITE_SCOPE, "offline_access"})
        self.assertEqual(self.call(refreshed["access_token"], "list_finance_organizations").status_code, 403)
        self.assertFalse(CrmCommand.objects.exists())

    def test_employee_consent_excludes_financial_access_and_other_organizations(self):
        FinanceMcpPrincipalOrganization.objects.create(principal=self.principal, organization=self.foreign)
        preview, granted = self.consent("crm.write finance.read offline_access")
        self.assertNotContains(preview, self.foreign.name)
        self.assertNotContains(preview, "Чтение финансовых показателей")
        self.assertEqual(set(granted["scope"].split()), {CRM_WRITE_SCOPE, "offline_access"})
        token = granted["access_token"]
        tools = {t["name"]: t["annotations"]["readOnlyHint"] for t in self.rpc(token, "tools/list", {}).json()["result"]["tools"]}
        self.assertFalse(tools["create_crm_deal"])
        self.assertTrue(tools["search_crm_records"])
        self.assertNotIn("get_finance_position", tools)
        self.assertEqual(self.call(token, "list_finance_organizations").status_code, 403)
        self.assertEqual(self.result(token, "list_crm_organizations")["organizations"], [{"id": self.org.pk, "name": self.org.name}])
        wrong = self.call(token, "create_crm_contact", organization_id=self.foreign.pk, operation_key="other",
                          customer={"contact": {"name": "Inaccessible"}})
        self.assertTrue(wrong.json()["result"]["isError"])
        self.assertFalse(Client.objects.filter(name="Inaccessible").exists())
        self.assertFalse(CrmCommand.objects.exists())

    def test_consent_preserves_the_shown_organization_set_after_membership_changes(self):
        FinanceMcpPrincipalOrganization.objects.create(principal=self.principal, organization=self.foreign)
        self.foreign.paid_until = timezone.now() + timedelta(days=30)
        self.foreign.save(update_fields=["paid_until"])
        preview, granted = self.consent(CRM_WRITE_SCOPE)
        token = granted["access_token"]
        self.assertNotContains(preview, self.foreign.name)
        OrganizationAccess.objects.create(user=self.user, organization=self.foreign, role="manager")
        params = preview.context["oauth_params"]
        url = reverse("finance_mcp_authorize")
        self.client.post(url, {**params, "decision": "approve"})
        later_grant = FinanceMcpGrant.objects.latest("pk")
        self.assertNotIn(f"crm.org:{self.foreign.pk}", later_grant.scopes)
        before = FinanceMcpGrant.objects.count()
        for changed in ({"crm_consent": ""}, {"state": "different"}):
            rejected = self.client.post(url, {**params, **changed, "decision": "approve"})
            self.assertEqual(parse_qs(urlsplit(rejected["Location"]).query)["error"], ["access_denied"])
        self.assertEqual(FinanceMcpGrant.objects.count(), before)
        self.assertEqual(self.result(token, "list_crm_organizations")["organizations"], [{"id": self.org.pk, "name": self.org.name}])
        denied = self.call(token, "create_crm_contact", organization_id=self.foreign.pk,
                           operation_key="newly-reachable", customer={"contact": {"name": "Чужая карточка"}})
        self.assertTrue(denied.json()["result"]["isError"])
        self.assertFalse(CrmCommand.objects.exists())

    def test_directory_deal_lead_task_comment_links_and_retries(self):
        token = self.consent(CRM_WRITE_SCOPE)[1]["access_token"]
        org = {"organization_id": self.org.pk}
        customer = {"contact": {"name": "Тестовое лицо", "email": "example@example.test"},
                    "company": {"name": "Тестовая компания", "inn": "1234567890"}}
        args = {**org, "operation_key": "client-example", "customer": customer}
        saved = self.result(token, "create_crm_contact", **args)
        self.assertEqual(saved, self.result(token, "create_crm_contact", **args))
        self.assertTrue(ClientCompanyLink.objects.filter(company_id=saved["company_id"], person_id=saved["contact_id"]).exists())
        self.assertEqual(self.result(token, "search_crm_records", **org, kind="company", query="1234567890")["records"][0]["id"], saved["company_id"])
        tender = next(p for p in self.result(token, "list_crm_pipelines", **org)["pipelines"] if p["code"] == "tender")
        args = {**org, "operation_key": "example-deal", "pipeline_id": tender["id"], "title": "Пример закупки",
                "customer": {"contact": {"id": saved["contact_id"]}, "company": {"id": saved["company_id"]}},
                "card_fields": {"amount": "100.00", "currency": "RUB", "amount_basis": "indicative", "work_subject": "Тендер TEST-123"},
                "next_action": self.action}
        deal = self.result(token, "create_crm_deal", **args)
        self.assertEqual(deal, self.result(token, "create_crm_deal", **args))
        self.assertEqual(CrmDeal.objects.get(pk=deal["deal_id"]).manager_id, self.user.pk)
        self.assertTrue(ServiceTask.objects.filter(pk=deal["task_id"], organization=self.org).exists())
        self.assertIn("deal=" + str(deal["deal_id"]), deal["url"])
        self.assertEqual(self.result(token, "search_crm_records", **org, kind="deal", query="TEST-123")["records"][0]["id"], deal["deal_id"])
        lead = self.result(token, "create_crm_lead", **org, operation_key="example-lead", title="Тестовый лид",
                           need="Уточнить объём", client_id=saved["company_id"], contact_id=saved["contact_id"], next_action=self.action)
        self.assertTrue(CrmLead.objects.filter(pk=lead["lead_id"], assignee=self.user, next_task_id=lead["task_id"]).exists())
        self.assertIn("lead=" + str(lead["lead_id"]), lead["url"])
        found = self.result(token, "search_crm_records", **org, kind="lead", query="Тестовая компания")["records"][0]
        self.assertEqual((found["id"], found["title"], found["url"]), (lead["lead_id"], "Тестовый лид", lead["url"]))
        for kind, card in (("lead", lead), ("deal", deal)):
            comment = {**org, "operation_key": "comment-" + kind, "kind": kind, "record_id": card[kind + "_id"],
                       "expected_revision": card["revision"], "body": "Условия проверены"}
            result = self.result(token, "add_crm_comment", **comment)
            self.assertEqual(self.result(token, "add_crm_comment", **comment), result)
            stale = self.call(token, "add_crm_comment", **{**comment, "operation_key": uuid4().hex})
            self.assertTrue(stale.json()["result"]["isError"])
        self.assertEqual(CrmCardComment.objects.count(), 2)
        self.assertEqual(ServiceTask.objects.count(), 2)
        audit = FinanceMcpAuditEvent.objects.filter(tool_name="create_crm_deal").first()
        self.assertEqual((audit.organization_ids, audit.grant.authorized_by_id), ([self.org.pk], self.user.pk))

    def test_no_partial_data_and_fresh_authorization_on_replay(self):
        token = self.consent(CRM_WRITE_SCOPE)[1]["access_token"]
        args = {"organization_id": self.org.pk, "operation_key": "directory-1",
                "customer": {"contact": {"name": "Новая персона"}, "company": {"id": 999999}}}
        self.assertTrue(self.call(token, "create_crm_contact", **args).json()["result"]["isError"])
        self.assertFalse(Client.objects.filter(name="Новая персона").exists())
        args["customer"].pop("company")
        self.result(token, "create_crm_contact", **args)
        for override in ({"customer": {"company": {"name": "Другая"}}}, {"actor_id": self.user.pk}):
            self.assertTrue(self.call(token, "create_crm_contact", **{**args, **override}).json()["result"]["isError"])
        self.employee.is_active = False
        self.employee.save(update_fields=["is_active"])
        self.assertTrue(self.call(token, "create_crm_contact", **args).json()["result"]["isError"])
        self.assertEqual(CrmCommand.objects.count(), 1)
        FinanceMcpGrant.objects.update(revoked_at=timezone.now())
        self.assertEqual(self.call(token, "create_crm_contact", **args).status_code, 401)

@override_settings(**MCP_SETTINGS)
@skipUnlessDBFeature("has_select_for_update")
class Service2CrmMcpConcurrencyTests(Service2CrmMcpFixture, TransactionTestCase):
    def threaded(self, operation):
        close_old_connections()
        try:
            return operation()
        finally:
            connections.close_all()

    def test_two_simultaneous_directory_creates_return_one_contact(self):
        token = self.consent(CRM_WRITE_SCOPE)[1]["access_token"]
        ready = Barrier(2)
        def create():
            auth = authenticate_bearer_header("Bearer " + token)
            ready.wait(timeout=10)
            return dispatch(auth, "create_crm_contact", {"organization_id": self.org.pk, "operation_key": "same-person",
                            "customer": {"contact": {"name": "Проверка повтора"}}})
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(self.threaded, create) for _ in range(2)]
            self.assertEqual(calls[0].result(timeout=20), calls[1].result(timeout=20))
        self.assertEqual(Client.objects.filter(name="Проверка повтора").count(), 1)
        self.assertEqual(CrmCommand.objects.filter(operation_key="same-person").count(), 1)

    def test_deal_replay_preserves_calendar_task_before_employee_lock_order(self):
        from pool_service.services import crm_commercial_commands
        from pool_service.services.task_feedback_permissions import lock_feedback_actor

        token = self.consent(CRM_WRITE_SCOPE)[1]["access_token"]
        args = {"organization_id": self.org.pk, "operation_key": "calendar-deal", "pipeline_id": self.pipeline.pk,
                "customer": {"contact": {"id": self.client_record.pk}}, "title": "Проверка календаря", "next_action": self.action}
        saved = self.result(token, "create_crm_deal", **args)
        locked, reading_task, release = Event(), Event(), Event()
        original = crm_commercial_commands._locked_pilot_tasks
        def observe(*args, **kwargs):
            reading_task.set()
            return original(*args, **kwargs)
        def calendar():
            with transaction.atomic():
                task = ServiceTask.objects.select_for_update().get(pk=saved["task_id"])
                locked.set()
                self.assertTrue(release.wait(timeout=10))
                lock_feedback_actor(task, self.user)
        def replay():
            return dispatch(authenticate_bearer_header("Bearer " + token), "create_crm_deal", args)
        with patch.object(crm_commercial_commands, "_locked_pilot_tasks", side_effect=observe), ThreadPoolExecutor(max_workers=2) as pool:
            editing = pool.submit(self.threaded, calendar)
            self.assertTrue(locked.wait(timeout=10))
            retrying = pool.submit(self.threaded, replay)
            try:
                self.assertTrue(reading_task.wait(timeout=10))
            finally:
                release.set()
            editing.result(timeout=20)
            self.assertEqual(retrying.result(timeout=20), saved)
