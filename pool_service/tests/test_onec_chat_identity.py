"""Conversation isolation and browser identity are independent of the OAuth owner."""
import base64
import hashlib
import json
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from threading import Barrier, Event, Thread
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlencode, urlsplit
from urllib.request import parse_http_list, parse_keqv_list
from uuid import uuid4
from xml.etree import ElementTree as ET

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from pool_service.models import Employee, FinanceMcpAccessToken, Organization, OrganizationAccess
from pool_service.onec_draft_models import OneCChatIdentity, OneCDraftRequest, OneCWriteFence
from pool_service.onec_chat_views import LEGACY_WIDGET_URI, PREVIOUS_WIDGET_URI, WIDGET_URI, return_url
from pool_service.reward_models import OneCAuthorIdentity
from pool_service.services import onec_chat_identity as identity
from pool_service.services import onec_chat_oauth as chat_oauth
from pool_service.services.onec_draft_requests import DraftUnavailable
from pool_service.services.onec_write_connection import ITEMS, WriteError
from pool_service.services.onec_write_documents import AUTHOR, ORDER
from pool_service.tests import test_onec_first_author as first_author
from pool_service.tests.test_onec_writes import BASE, CAT, SCHEMA, xml_schema

USERS = "Catalog_Пользователи"
SITE = first_author.SITE
EDM = "{http://schemas.microsoft.com/ado/2009/11/edm}"


def author_schema():
    root = ET.fromstring(xml_schema())
    node = root.find(f"{EDM}EntityType[@Name='{ORDER}']")
    ET.SubElement(node, EDM + "NavigationProperty", Name="Автор", Relationship="StandardODATA.AuthorLink",
                  FromRole="Document", ToRole="User")
    link = ET.SubElement(root, EDM + "Association", Name="AuthorLink")
    ET.SubElement(link, EDM + "End", Role="Document", Type="StandardODATA." + ORDER, Multiplicity="*")
    ET.SubElement(link, EDM + "End", Role="User", Type="StandardODATA." + USERS, Multiplicity="0..1")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@override_settings(ONEC_MCP_DIRECT_DRAFTS_ENABLED=True, ONEC_MCP_CHAT_IDENTITY_ENABLED=True,
    SITE_URL=SITE, ADVISOR_FINANCE_MCP_AUTH_ISSUER=SITE,
    ONEC_ODATA_BASE_URL=BASE, ONEC_ODATA_USERNAME="reader", ONEC_ODATA_PASSWORD="test-read",
    ONEC_MCP_DRAFT_USERNAME="draft-service", ONEC_MCP_DRAFT_PASSWORD="test-write")
class ChatIdentityTests(TestCase):
    token = first_author.FirstAuthorTests.token

    def setUp(self):
        self.enterContext(patch.dict(SCHEMA, {USERS: {**CAT, "Недействителен": "Edm.Boolean", "Служебный": "Edm.Boolean"}}))
        first_author.FirstAuthorTests.setUp(self)
        self.enterContext(override_settings(ALLOWED_HOSTS=["testserver", "service2.example", "rovik.example"]))
        self.client.defaults["HTTP_HOST"] = urlsplit(SITE).netloc
        self.enterContext(patch("pool_service.tests.test_onec_writes.xml_schema", side_effect=author_schema))
        self.peer = get_user_model().objects.create_user("synthetic-peer", first_name="Другой сотрудник")
        OrganizationAccess.objects.create(user=self.peer, organization=self.org, role="manager")
        self.author, self.mapping = self.map_user(self.actor, "Сотрудник А")
        self.peer_author, self.peer_mapping = self.map_user(self.peer, "Сотрудник Б")
        self.bearer = self.token()

    def map_user(self, user, name):
        ref = self.fresh.seed(USERS, Description=name, Недействителен=False, Служебный=False)
        employee = Employee.objects.create(organization=self.org, user=user, display_name=name)
        mapping = OneCAuthorIdentity.objects.create(organization=self.org, employee=employee,
            onec_user_id=ref, raw_name=name, status="mapped", confirmed_by=self.actor, confirmed_at=timezone.now())
        return ref, mapping

    def rpc(self, method, params, token=None, *, version="2025-11-25"):
        return self.client.post(reverse("onec_drafts_mcp"), data=json.dumps({"jsonrpc": "2.0", "id": 1,
            "method": method, "params": params}), content_type="application/json", HTTP_ACCEPT="application/json",
            HTTP_AUTHORIZATION="Bearer " + (token or self.bearer), HTTP_MCP_PROTOCOL_VERSION=version)

    def call(self, name="get_chat_identity", args=None, *, chat="chat-a", subject="person-a", token=None, metadata=True):
        params = {"name": name, "arguments": args or {}}
        if metadata:
            params["_meta"] = {"openai/session": chat, "openai/subject": subject}
        payload = self.rpc("tools/call", params, token).json()
        return payload["result"] if "result" in payload else payload

    def confirmation_link(self, result):
        self.assertEqual(result["structuredContent"]["status"], "confirmation_required")
        self.assertNotIn("_meta", result)
        url = result["structuredContent"]["confirmation_url"]
        self.assertTrue(url.startswith(SITE + "/onec/drafts/identity/"))
        self.assertIn(url, result["content"][0]["text"])
        return url

    def chat_scope(self, result):
        # Keep previously issued OAuth chat scopes/callbacks under regression tests.
        # New MCP calls no longer issue scope challenges for pending chats.
        token = unquote(urlsplit(self.confirmation_link(result)).path).rstrip("/").rsplit("/", 1)[1]
        return chat_oauth.SCOPE_PREFIX + token

    def start(self, **kwargs):
        return urlsplit(self.confirmation_link(self.call(**kwargs))).path

    def confirm(self, user=None, **kwargs):
        path = self.start(**kwargs)
        self.client.force_login(user or self.actor)
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        response = self.client.post(path, {"account_binding": page.context["account_binding"]})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["done"], response.context["message"])
        return path

    def test_no_metadata_or_model_argument_can_confirm_or_write(self):
        for metadata in (None, {}, {"openai/session": "chat"}, {"openai/session": " ", "openai/subject": "x"}):
            response = self.rpc("tools/call", {"name": "create_1c_document", "arguments": self.doc, "_meta": metadata})
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("WWW-Authenticate", response)
            result = response.json()["result"]
            self.assertTrue(result["isError"])
            self.assertNotIn("_meta", result)
        result = self.call("create_1c_document", {**self.doc, "openai/session": "chat-a", "openai/subject": "person-a"}, metadata=False)
        self.assertTrue(result["isError"])
        self.assertFalse(OneCChatIdentity.objects.exists())
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(self.fresh.posts)

    def test_anonymous_tools_signal_oauth_linking_without_starting_business_actions(self):
        tools = self.client.post(reverse("onec_drafts_mcp"), data=json.dumps({"jsonrpc": "2.0", "id": 1,
            "method": "tools/list", "params": {}}), content_type="application/json",
            HTTP_ACCEPT="application/json").json()["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools}, {
            "get_chat_identity", "create_1c_document", "request_nomenclature", "create_1c_nomenclature", "list_nomenclature_categories",
            "request_counterparty", "create_1c_counterparty"})
        with patch.object(identity, "begin") as begin, patch("pool_service.onec_drafts_views.writes") as writes:
            for tool in tools:
                with self.subTest(tool=tool["name"]):
                    self.assertEqual(tool["securitySchemes"], [{"type": "oauth2", "scopes": ["service2.onec.drafts"]}])
                    self.assertEqual(tool["_meta"]["securitySchemes"], tool["securitySchemes"])
                    response = self.client.post(reverse("onec_drafts_mcp"), data=json.dumps({"jsonrpc": "2.0", "id": 2,
                        "method": "tools/call", "params": {"name": tool["name"], "arguments": {}}}),
                        content_type="application/json", HTTP_ACCEPT="application/json")
                    self.assertEqual(response.status_code, 401)
                    result = response.json()["result"]
                    self.assertTrue(result["isError"])
                    challenges = result["_meta"]["mcp/www_authenticate"]
                    self.assertEqual(len(challenges), 1)
                    self.assertEqual(response["WWW-Authenticate"], challenges[0])
                    self.assertTrue(challenges[0].startswith("Bearer "))
                    params = parse_keqv_list(parse_http_list(challenges[0][7:]))
                    self.assertEqual(params["error"], "insufficient_scope")
                    self.assertTrue(params["error_description"])
                    self.assertEqual(params["scope"].split(), ["service2.onec.drafts", "offline_access"])
                    self.assertEqual(params["resource_metadata"], SITE + "/.well-known/oauth-protected-resource/mcp/1c-drafts")
            begin.assert_not_called()
            self.assertEqual(writes.mock_calls, [])
        self.assertFalse(OneCChatIdentity.objects.exists())
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(self.fresh.posts)

    def test_expired_oauth_token_returns_complete_reconnection_challenge(self):
        FinanceMcpAccessToken.objects.update(expires_at=timezone.now()-timedelta(seconds=1))
        with patch.object(identity, "begin") as begin:
            response = self.rpc("tools/call", {"name": "get_chat_identity", "arguments": {}})
            begin.assert_not_called()
        self.assertEqual(response.status_code, 401)
        challenge = response["WWW-Authenticate"]
        self.assertTrue(challenge.startswith("Bearer "))
        params = parse_keqv_list(parse_http_list(challenge[7:]))
        self.assertEqual(params["error"], "invalid_token")
        self.assertTrue(params["error_description"])
        self.assertEqual(params["scope"].split(), ["service2.onec.drafts", "offline_access"])
        self.assertEqual(params["resource_metadata"], SITE + "/.well-known/oauth-protected-resource/mcp/1c-drafts")
        self.assertFalse(OneCChatIdentity.objects.exists())
        self.assertFalse(self.fresh.posts)

    @override_settings(SITE_URL="https://retired.example", ONEC_DRAFTS_RESOURCE_URL="")
    def test_drafts_discovery_and_challenge_use_current_login_host(self):
        metadata = self.client.get(reverse("onec_drafts_resource_metadata")).json()
        self.assertEqual(metadata["resource"], SITE + "/mcp/1c-drafts")
        self.assertEqual(metadata["authorization_servers"], [SITE])
        response = self.client.post(reverse("onec_drafts_mcp"), data=json.dumps({"jsonrpc": "2.0", "id": 1,
            "method": "tools/call", "params": {"name": "get_chat_identity", "arguments": {}}}),
            content_type="application/json", HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 401)
        challenge = parse_keqv_list(parse_http_list(response["WWW-Authenticate"][7:]))
        self.assertEqual(challenge["resource_metadata"], SITE + "/.well-known/oauth-protected-resource/mcp/1c-drafts")
        self.assertNotIn("retired.example", json.dumps(response.json()))
        self.confirm()
        self.assertEqual(self.call()["structuredContent"]["status"], "confirmed")
        self.assertFalse(self.fresh.posts)

    @override_settings(SITE_URL="https://retired.example", ONEC_DRAFTS_RESOURCE_URL="")
    def test_retired_resource_tokens_are_not_rebound_to_new_host(self):
        token = FinanceMcpAccessToken.objects.get(token_hash=hashlib.sha256(self.bearer.encode()).hexdigest())
        token.audience = "https://retired.example/mcp/1c-drafts"
        token.save(update_fields=["audience"])
        token.grant.resource = token.audience
        token.grant.save(update_fields=["resource"])
        response = self.rpc("tools/call", {"name": "create_1c_document", "arguments": self.doc,
            "_meta": {"openai/session": "chat-a", "openai/subject": "person-a"}})
        self.assertEqual(response.status_code, 401)
        challenge = parse_keqv_list(parse_http_list(response["WWW-Authenticate"][7:]))
        self.assertEqual(challenge["resource_metadata"], SITE + "/.well-known/oauth-protected-resource/mcp/1c-drafts")
        token.refresh_from_db()
        self.assertEqual(token.audience, "https://retired.example/mcp/1c-drafts")
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(self.fresh.posts)

    def test_confirmation_get_and_csrf_protected_post_never_create_documents(self):
        path = self.start(name="create_1c_document", args=self.doc)
        self.client.force_login(self.actor)
        page = self.client.get(path)
        self.assertContains(page, "Сотрудник А")
        self.assertNotContains(page, "Поставщик")
        self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.actor)
        self.assertEqual(csrf.post(path, {"account_binding": page.context["account_binding"]}).status_code, 403)
        self.client.post(path, {"account_binding": page.context["account_binding"]})
        self.assertIsNotNone(OneCChatIdentity.objects.get().confirmed_at)
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(self.fresh.posts)

    @override_settings(CSRF_COOKIE_SECURE=True, SESSION_COOKIE_SECURE=True)
    def test_secure_confirmation_accepts_same_origin_form_and_rejects_forged_posts(self):
        path = self.start()
        browser = Client(enforce_csrf_checks=True, HTTP_HOST=urlsplit(SITE).netloc)
        browser.force_login(self.actor)
        page = browser.get(path, secure=True)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page["Referrer-Policy"], "same-origin")
        self.assertNotContains(page, '<meta name="referrer" content="no-referrer">')
        self.assertTemplateUsed(page, "pool_service/base.html")
        fields = {"account_binding": page.context["account_binding"],
                  "csrfmiddlewaretoken": str(page.context["csrf_token"])}
        for data, headers in (
            ({"account_binding": fields["account_binding"]}, {"HTTP_REFERER": SITE + path}),
            (fields, {}),
            (fields, {"HTTP_REFERER": "https://outside.example/"}),
            (fields, {"HTTP_REFERER": SITE + path, "HTTP_ORIGIN": "https://outside.example"}),
        ):
            with self.subTest(headers=headers, has_token="csrfmiddlewaretoken" in data):
                self.assertEqual(browser.post(path, data, secure=True, **headers).status_code, 403)
                self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)
        # Some mobile authorization browsers omit Origin on same-site form POSTs.
        approved = browser.post(path, fields, secure=True, HTTP_REFERER=SITE + path)
        self.assertEqual(approved.status_code, 200)
        self.assertTrue(approved.context["done"])
        self.assertEqual(OneCChatIdentity.objects.get().user_id, self.actor.pk)
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(self.fresh.posts)

    @override_settings(SITE_URL="https://rovik.example", ONEC_DRAFTS_RESOURCE_URL="https://rovik.example/mcp/1c-drafts")
    def test_confirmation_link_uses_login_host_with_separate_mcp_resource(self):
        resource = "https://rovik.example/mcp/1c-drafts"
        access_token = FinanceMcpAccessToken.objects.get(token_hash=hashlib.sha256(self.bearer.encode()).hexdigest())
        access_token.audience = resource
        access_token.save(update_fields=["audience"])
        access_token.grant.resource = resource
        access_token.grant.save(update_fields=["resource"])
        self.client.defaults["HTTP_HOST"] = "rovik.example"
        result = self.call()
        url = self.confirmation_link(result)
        self.assertTrue(url.startswith(SITE + "/onec/drafts/identity/"))
        content = self.rpc("resources/read", {"uri": WIDGET_URI}).json()["result"]["contents"][0]
        self.assertEqual(content["_meta"]["openai/widgetCSP"]["redirect_domains"], [SITE])
        self.client.defaults["HTTP_HOST"] = urlsplit(SITE).netloc
        self.client.force_login(self.actor)
        page = self.client.get(url, secure=True)
        self.assertContains(page, "Сотрудник А")
        self.assertContains(page, "Разрешить доступ")
        self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)
        access_token.refresh_from_db()
        self.assertEqual(access_token.audience, resource)
        self.assertFalse(self.fresh.posts)

    def test_old_alias_link_uses_existing_login_session_and_preserves_chat_return(self):
        path = self.start()
        callback = "https://chatgpt.com/c/synthetic-chat?resume=identity&source=widget"
        alias = Client(HTTP_HOST="rovik.example")
        response = alias.get(path, {"redirectUrl": callback, "untrusted": "drop"}, secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(SITE + path + "?"))
        self.assertEqual(parse_qs(urlsplit(response.url).query), {"redirectUrl": [callback]})
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertNotIn("sessionid", response.cookies)
        self.client.force_login(self.actor)
        page = self.client.get(response.url, secure=True)
        self.assertContains(page, "Сотрудник А")
        self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)
        confirmed = self.client.post(path, {"account_binding": page.context["account_binding"]}, secure=True)
        self.assertEqual(confirmed.url, callback)
        self.assertEqual(self.call()["structuredContent"]["status"], "confirmed")
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(self.fresh.posts)

    def test_alias_redirect_drops_untrusted_return_and_revoked_links_stay_closed(self):
        path = self.start()
        alias = Client(HTTP_HOST="rovik.example")
        response = alias.get(path, {"redirectUrl": "https://chatgpt.com.evil.example/", "next": "https://evil.example/"})
        self.assertEqual(response.url, SITE + path)
        OneCChatIdentity.objects.update(revoked_at=timezone.now())
        self.assertEqual(alias.get(path).status_code, 404)
        self.assertFalse(self.fresh.posts)

    def test_parallel_chats_keep_different_authors_without_changing_oauth_owner(self):
        self.confirm()
        self.confirm(self.peer, chat="chat-b")
        for chat, author, user in (("chat-a", self.author, self.actor), ("chat-b", self.peer_author, self.peer)):
            result = self.call("create_1c_document", self.doc, chat=chat)
            self.assertFalse(result["isError"], result)
            self.assertEqual(self.fresh.posts[-1][1][AUTHOR], author)
            self.assertIs(self.fresh.posts[-1][1]["Posted"], False)
            row = OneCDraftRequest.objects.get(chat_identity__user=user)
            self.assertEqual((row.user_id, str(row.confirmed_author)), (user.pk, author))
            self.assertTrue(result["structuredContent"]["results"][0]["initial_author_matches"])
        grant = FinanceMcpAccessToken.objects.get(token_hash=hashlib.sha256(self.bearer.encode()).hexdigest()).grant
        self.assertEqual(grant.authorized_by_id, self.actor.pk)
        self.assertEqual(self.call()["structuredContent"]["employee_name"], "Сотрудник А")

    def test_validation_failure_keeps_peer_consent_without_browser_session(self):
        self.confirm(self.peer)
        confirmed = OneCChatIdentity.objects.get()
        original_binding = (confirmed.pk, confirmed.confirmed_at, confirmed.grant_id, confirmed.author_ref)
        self.client.logout()
        message = "Для этого документа ещё не настроена проверка обязательных реквизитов 1С."
        with patch("pool_service.services.onec_write_documents.require_profile", side_effect=WriteError(message)):
            response = self.rpc("tools/call", {"name": "create_1c_document", "arguments": self.doc,
                "_meta": {"openai/session": "chat-a", "openai/subject": "person-a"}})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("WWW-Authenticate", response)
        result = response.json()["result"]
        self.assertTrue(result["isError"])
        self.assertNotIn("_meta", result)
        self.assertEqual(result["structuredContent"], {"status": "operation_blocked", "message": message,
            "next_action": "resolve_reported_issue_in_chat"})
        self.assertIn("не запрашивает вход в веб-кабинет", result["content"][0]["text"])
        self.assertFalse(self.fresh.posts)
        self.assertEqual(self.call()["structuredContent"], {"status": "confirmed", "employee_name": "Сотрудник Б"})
        confirmed.refresh_from_db()
        self.assertEqual((confirmed.pk, confirmed.confirmed_at, confirmed.grant_id, confirmed.author_ref), original_binding)
        self.assertEqual(OneCChatIdentity.objects.count(), 1)
        # The same confirmed chat can write after the blocker is fixed, without a web login.
        created = self.call("create_1c_document", self.doc)
        self.assertFalse(created["isError"], created)
        self.assertEqual(len(self.fresh.posts), 1)
        self.assertEqual(self.fresh.posts[0][1][AUTHOR], self.peer_author)

    def test_invalid_intent_returns_data_error_without_reconfirmation(self):
        self.confirm()
        result = self.call("create_1c_document", {**self.doc, "unexpected_field": "invalid"})
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["status"], "operation_blocked")
        self.assertNotIn("confirmation_url", result["structuredContent"])
        self.assertNotIn("_meta", result)
        self.assertFalse(self.fresh.posts)
        self.assertEqual(self.call()["structuredContent"]["status"], "confirmed")

    def test_changed_chat_subject_or_grant_requires_new_identity(self):
        self.confirm()
        for kwargs in ({"chat": "other"}, {"subject": "other"}, {"token": self.token()}):
            self.confirmation_link(self.call(**kwargs))
        self.assertEqual(OneCChatIdentity.objects.filter(confirmed_at__isnull=False).count(), 1)

    def test_confirmation_cannot_switch_accounts_or_reuse_old_account_binding(self):
        path = self.start()
        self.client.force_login(self.actor)
        page = self.client.get(path)
        original = page.context["account_binding"]
        self.client.force_login(self.peer)
        response = self.client.post(path, {"account_binding": original})
        self.assertFalse(response.context["done"])
        self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)
        page = self.client.get(path)
        self.client.post(path, {"account_binding": page.context["account_binding"]})
        self.client.force_login(self.actor)
        self.assertEqual(self.client.post(path, {"account_binding": original}).status_code, 404)
        self.assertEqual(OneCChatIdentity.objects.get().user_id, self.peer.pk)

    def test_expired_challenge_rotates_and_old_link_never_confirms(self):
        old = self.start()
        OneCChatIdentity.objects.update(challenge_expires_at=timezone.now()-timedelta(seconds=1))
        new = self.start()
        self.assertNotEqual(old, new)
        self.client.force_login(self.actor)
        self.assertEqual(self.client.get(old).status_code, 404)
        self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)

    def test_mapping_change_or_ambiguity_closes_existing_chat(self):
        self.confirm()
        self.mapping.onec_user_id = self.peer_author
        # Remove the competing mapping before changing this employee's mapping.
        self.peer_mapping.delete()
        self.mapping.save(update_fields=["onec_user_id"])
        self.assertTrue(self.call("create_1c_document", self.doc)["isError"])
        self.mapping.onec_user_id = self.author
        self.mapping.save(update_fields=["onec_user_id"])
        OneCAuthorIdentity.objects.create(organization=self.org, employee=self.mapping.employee,
            onec_user_id=str(uuid4()), status="mapped", confirmed_by=self.actor, confirmed_at=timezone.now())
        self.assertTrue(self.call()["isError"])
        self.assertFalse(self.fresh.posts)

    def test_missing_mapping_and_inactive_native_author_fail_closed(self):
        path = self.start()
        self.mapping.confirmed_at = None
        self.mapping.save(update_fields=["confirmed_at"])
        self.client.force_login(self.actor)
        page = self.client.get(path)
        self.client.post(path, {"account_binding": page.context["account_binding"]})
        self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)
        self.mapping.confirmed_at = timezone.now()
        self.mapping.save(update_fields=["confirmed_at"])
        self.confirm()
        self.fresh.objects[USERS][0]["Недействителен"] = True
        self.assertTrue(self.call("create_1c_document", self.doc)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_revoked_employee_or_chat_denies_existing_receipt(self):
        self.confirm(self.peer)
        self.assertFalse(self.call("create_1c_document", self.doc)["isError"])
        Employee.objects.filter(pk=self.peer_mapping.employee_id).update(employment_status="dismissed")
        self.assertTrue(self.call("create_1c_document", self.doc)["isError"])
        Employee.objects.filter(pk=self.peer_mapping.employee_id).update(employment_status="employed")
        OneCChatIdentity.objects.update(revoked_at=timezone.now())
        self.assertTrue(self.call("create_1c_document", self.doc)["isError"])
        self.assertEqual(len(self.fresh.posts), 1)

    def test_revoked_oauth_prevents_browser_confirmation_and_tool_access(self):
        path = self.start()
        grant = OneCChatIdentity.objects.get().grant
        grant.revoked_at = timezone.now()
        grant.save(update_fields=["revoked_at"])
        self.client.force_login(self.actor)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.rpc("tools/list", {}).status_code, 401)

    def test_lost_post_reconciles_once_and_preserves_initial_author_check(self):
        self.confirm()
        self.fresh.lose_response = True
        uncertain = self.call("create_1c_document", self.doc)
        self.assertTrue(uncertain["isError"])
        self.assertIn("не создавайте документ повторно другим способом", uncertain["content"][-1]["text"])
        self.fresh.lose_response = False
        result = self.call("create_1c_document", self.doc)
        self.assertFalse(result["isError"], result)
        self.assertTrue(result["structuredContent"]["results"][0]["initial_author_matches"])
        self.fresh.objects[ORDER][0].update({AUTHOR: self.peer_author, "Posted": True})
        result = self.call("create_1c_document", self.doc)
        self.assertFalse(result["isError"], result)
        self.assertTrue(result["structuredContent"]["results"][0]["initial_author_matches"])
        self.assertEqual(len(self.fresh.posts), 1)

    def test_unexpected_native_author_is_sticky_and_never_recreated(self):
        self.confirm()
        self.fresh.auto_author = self.peer_author
        first = self.call("create_1c_document", self.doc)
        self.assertTrue(first["isError"], first)
        receipt = first["structuredContent"]["results"][0]
        self.assertEqual((receipt["status"], receipt["number"]), ("author_mismatch", "D-001"))
        self.assertIn("не создавайте документ повторно другим способом", first["content"][-1]["text"])
        self.assertFalse(OneCWriteFence.objects.get().author_matches)
        self.fresh.objects[ORDER][0][AUTHOR] = self.author
        self.assertTrue(self.call("create_1c_document", self.doc)["isError"])
        self.assertEqual(len(self.fresh.posts), 1)

    def test_cards_preview_and_digest_are_bound_to_same_chat(self):
        self.confirm()
        preview = self.call("request_nomenclature", {"name": "Тест", "item_type": "Услуга", "vat_category": "Общая", "unit": "шт", "article": "TEST-2"})
        self.assertFalse(preview["isError"], preview)
        content = preview["structuredContent"]
        self.assertNotIn("review_url", content)
        self.assertFalse(self.fresh.posts)
        args = {key: content[key] for key in ("request_id", "confirmation_digest")}
        self.assertTrue(self.call("create_1c_nomenclature", {**args, "confirmation_digest": "wrong"})["isError"])
        self.confirm(chat="chat-b")
        self.assertTrue(self.call("create_1c_nomenclature", args, chat="chat-b")["isError"])
        result = self.call("create_1c_nomenclature", args)
        self.assertFalse(result["isError"], result)
        self.assertEqual(self.fresh.posts[0][0], ITEMS)
        self.assertFalse(self.call("create_1c_nomenclature", args)["isError"])
        self.assertEqual(len(self.fresh.posts), 1)
        detail = self.client.get(reverse("onec_drafts_detail", args=[content["request_id"]]))
        self.assertTrue(detail.context["history_only"])

    def test_cards_mapping_revoked_after_preview_blocks_creation(self):
        self.confirm()
        content = self.call("request_nomenclature", {"name": "Тест", "item_type": "Услуга", "vat_category": "Общая", "unit": "шт", "article": "TEST-3"})["structuredContent"]
        self.mapping.status = "excluded"
        self.mapping.save(update_fields=["status"])
        args = {key: content[key] for key in ("request_id", "confirmation_digest")}
        self.assertTrue(self.call("create_1c_nomenclature", args)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_new_stock_cards_require_product_category_and_photo_in_chat(self):
        self.confirm()
        result = self.call("request_nomenclature", {"name": "Тест", "vat_category": "Общая", "unit": "шт", "article": "STOCK-PHOTO"})
        self.assertTrue(result["isError"])
        self.assertIn("category", result["structuredContent"]["message"])
        self.assertIn("photo_url", result["structuredContent"]["message"])
        self.assertFalse(self.fresh.posts)

    def test_old_bare_stock_plan_cannot_create_an_unaccounted_card(self):
        self.confirm()
        # Simulate the saved confirmation issued before category/photo/account plans.
        with patch("pool_service.services.onec_nomenclature_enrichment.review_enrichment", return_value={}):
            preview = self.call("request_nomenclature", {"name": "Тест", "vat_category": "Общая", "unit": "шт", "article": "OLD-STOCK"})
        self.assertFalse(preview["isError"], preview)
        args = {k: preview["structuredContent"][k] for k in ("request_id", "confirmation_digest")}
        result = self.call("create_1c_nomenclature", args)
        self.assertTrue(result["isError"], result)
        self.assertIn("счетов учёта", str(result))
        self.assertFalse(self.fresh.posts)
        self.assertFalse(OneCWriteFence.objects.exists())

    def test_chat_stock_preview_photo_digest_create_and_revocation(self):
        from io import BytesIO
        from PIL import Image
        from .test_onec_nomenclature_enrichment import PhotoEndpoint
        from pool_service.services.onec_nomenclature_enrichment import CATEGORIES, FILES, EMPTY, CATEGORY_FIELDS, FILE_FIELDS
        from pool_service.services.onec_nomenclature_accounts import ACCOUNT_FIELDS
        self.confirm()
        self.enterContext(patch.dict(SCHEMA, {
            CATEGORIES: {**CAT, **CATEGORY_FIELDS, "Code": "Edm.String", "Parent_Key": "Edm.Guid", **dict.fromkeys(ACCOUNT_FIELDS, "Edm.Guid")},
            FILES: {**CAT, **FILE_FIELDS},
            ITEMS: {**SCHEMA[ITEMS], "ФайлКартинки_Key": "Edm.Guid", "DataVersion": "Edm.String", "КатегорияНоменклатуры_Key": "Edm.Guid"},
        }))
        fresh = PhotoEndpoint()
        fresh.objects.update(self.fresh.objects)
        fresh.seed(CATEGORIES, Description="Шаблон учёта запасов", IsFolder=False, ТипНоменклатурыПоУмолчанию="Запас", Parent_Key=EMPTY)
        self.fresh = fresh
        self.enterContext(patch("pool_service.services.onec_write_connection.build_opener", return_value=fresh))
        raw = BytesIO()
        Image.new("RGB", (40, 30), "green").save(raw, "PNG")
        self.enterContext(patch("pool_service.avito_services_media._download", return_value=raw.getvalue()))
        card = {"name": "Тестовый товар", "unit": "шт", "article": "CHAT-PHOTO-1", "vat_category": "Общая",
                "category": "Новая категория", "accounting_category": "Шаблон учёта запасов", "photo_url": "https://images.example.test/photo.png"}
        preview = self.call("request_nomenclature", card)
        self.assertFalse(preview["isError"], preview)
        self.assertEqual(preview["structuredContent"]["resolved"][0]["category"]["action"], "create")
        images = [c for c in preview["content"] if c["type"] == "image"]
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]["mimeType"], "image/jpeg")
        self.assertNotIn(images[0]["data"], json.dumps(preview["structuredContent"]))
        self.assertFalse(fresh.posts)
        args = {k: preview["structuredContent"][k] for k in ("request_id", "confirmation_digest")}
        self.confirm(chat="other-photo-chat")
        self.assertTrue(self.call("create_1c_nomenclature", args, chat="other-photo-chat")["isError"])
        self.assertTrue(self.call("create_1c_nomenclature", {**args, "confirmation_digest": "wrong"})["isError"])
        self.assertFalse(fresh.posts)
        result = self.call("create_1c_nomenclature", args)
        self.assertFalse(result["isError"], result)
        self.assertEqual(result["structuredContent"]["results"][0]["photo_status"], "verified")
        self.assertEqual([entity for entity, _body in fresh.posts], [CATEGORIES, ITEMS, FILES])
        self.assertFalse(self.call("create_1c_nomenclature", args)["isError"])
        self.assertEqual(len(fresh.posts), 3)
        second = self.call("request_nomenclature", {**card, "article": "CHAT-PHOTO-2"})
        self.assertFalse(second["isError"], second)
        args = {k: second["structuredContent"][k] for k in ("request_id", "confirmation_digest")}
        self.mapping.status = "excluded"
        self.mapping.save(update_fields=["status"])
        self.assertTrue(self.call("create_1c_nomenclature", args)["isError"])
        self.assertEqual(len(fresh.posts), 3)

    def test_category_lookup_requires_same_chat_confirmation_and_current_access(self):
        from pool_service.services.onec_nomenclature_enrichment import CATEGORIES, CATEGORY_FIELDS, EMPTY
        from pool_service.services.onec_nomenclature_accounts import ACCOUNT_FIELDS
        self.confirm()
        self.enterContext(patch.dict(SCHEMA, {CATEGORIES: {**CAT, **CATEGORY_FIELDS, "Parent_Key": "Edm.Guid", **dict.fromkeys(ACCOUNT_FIELDS, "Edm.Guid")}}))
        raw = json.dumps({"value": [{"Ref_Key": str(uuid4()), "Description": "Категория", "Parent_Key": EMPTY,
                                    "ТипНоменклатурыПоУмолчанию": "Запас", **dict.fromkeys(ACCOUNT_FIELDS, EMPTY)}]}).encode()
        with patch("pool_service.services.onec_write_connection.FreshWriter._call", return_value=(raw, None)) as read:
            self.assertTrue(self.call("list_nomenclature_categories", {}, chat="other-chat")["isError"])
            self.assertFalse(read.called)
            result = self.call("list_nomenclature_categories", {})
            self.assertFalse(result["isError"], result)
            self.assertEqual(result["structuredContent"]["categories"][0]["name"], "Категория")
            self.mapping.status = "excluded"
            self.mapping.save(update_fields=["status"])
            read.reset_mock()
            self.assertTrue(self.call("list_nomenclature_categories", {})["isError"])
            self.assertFalse(read.called)

    def test_oauth_connection_resumes_consent_after_password_login(self):
        self.actor.set_password("synthetic-login-password")
        self.actor.save(update_fields=["password"])
        params = {"client_id": self.app.client_id, "redirect_uri": first_author.REDIRECT,
            "resource": "https://rovik.example/mcp/1c-drafts", "response_type": "code",
            "state": "synthetic + / &=state", "code_challenge_method": "S256",
            "code_challenge": "A" * 43, "scope": "service2.onec.drafts offline_access"}
        authorize = reverse("finance_mcp_authorize") + "?" + urlencode(params)
        token_count = FinanceMcpAccessToken.objects.count()
        with override_settings(SITE_URL="https://rovik.example", ONEC_DRAFTS_RESOURCE_URL=params["resource"]):
            login = self.client.get(authorize)
            self.assertEqual(login.status_code, 302)
            self.assertTrue(login.url.startswith(reverse("login") + "?next="))
            response = self.client.post(login.url, {"username": self.actor.username,
                "password": "synthetic-login-password"})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.url, authorize)
            consent = self.client.get(response.url)
            self.assertEqual(consent.status_code, 200)
            self.assertTemplateUsed(consent, "pool_service/operations_mcp/authorize.html")
            self.assertEqual(consent.context["oauth_params"], params)
            self.assertTrue(consent.context["onec_chat_identity"])
        self.assertEqual(FinanceMcpAccessToken.objects.count(), token_count)
        self.assertFalse(OneCChatIdentity.objects.exists())
        self.assertFalse(self.fresh.posts)

    def test_password_login_rejects_external_and_lookalike_oauth_returns(self):
        self.actor.set_password("synthetic-login-password")
        self.actor.save(update_fields=["password"])
        for next_url in ("https://outside.example/oauth/finance/authorize?state=x",
                "//outside.example/oauth/finance/authorize?state=x",
                "/oauth/finance/authorize-elsewhere?state=x", "/oauth/finance/authorize/extra?state=x"):
            with self.subTest(next_url=next_url):
                self.client.logout()
                response = self.client.post(reverse("login") + "?" + urlencode({"next": next_url}),
                    {"username": self.actor.username, "password": "synthetic-login-password"})
                self.assertEqual(response.status_code, 302)
                self.assertNotEqual(response.url, next_url)
                self.assertNotIn("outside.example", response.url)
                self.assertNotIn("/oauth/", response.url)

    def test_chatgpt_return_survives_login_and_only_allows_exact_https_host(self):
        path = self.start()
        callback = "https://chatgpt.com/c/synthetic-chat?resume=identity"
        response = self.client.get(path, {"redirectUrl": callback})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("redirectUrl", response.url)
        self.actor.set_password("synthetic-login-password")
        self.actor.save(update_fields=["password"])
        logged_in = self.client.post(response.url, {"username": self.actor.username,
            "password": "synthetic-login-password"})
        self.assertEqual(logged_in.status_code, 302)
        self.assertEqual(logged_in.url, path)
        page = self.client.get(path)
        response = self.client.post(path, {"account_binding": page.context["account_binding"]})
        self.assertEqual(response.url, callback)
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        for url in ("https://chatgpt.com.evil.example/c/x", "http://chatgpt.com/c/x", "https://other@chatgpt.com/c/x",
                "https://chatgpt.com:444/c/x", "//chatgpt.com/c/x", " https://chatgpt.com/c/x",
                "https://chatgpt.com/c/x\\outside", "https://@chatgpt.com/c/x", "https://chatgpt.com/c/x\x7f"):
            self.assertEqual(return_url(url), "")

    def test_host_return_reopens_only_already_confirmed_chat_for_same_employee(self):
        path = self.confirm()
        before = OneCChatIdentity.objects.get().confirmed_at
        callback = "https://chatgpt.com/c/synthetic-confirmed?resume=identity"
        response = self.client.get(path, {"redirectUrl": callback}, secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, callback)
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertEqual(OneCChatIdentity.objects.get().confirmed_at, before)
        self.client.force_login(self.peer)
        self.assertEqual(self.client.get(path, {"redirectUrl": callback}, secure=True).status_code, 404)
        self.assertFalse(self.fresh.posts)

    def test_concurrent_confirmation_pages_keep_their_own_host_return(self):
        first, second = self.start(chat="first"), self.start(chat="second")
        self.client.force_login(self.actor)
        callbacks = ["https://chatgpt.com/c/synthetic-first", "https://chatgpt.com/c/synthetic-second"]
        pages = [self.client.get(path, {"redirectUrl": callback}, secure=True)
                 for path, callback in zip((first, second), callbacks)]
        self.assertEqual(OneCChatIdentity.objects.filter(confirmed_at__isnull=False).count(), 0)
        for i in (1, 0):
            response = self.client.post((first, second)[i],
                {"account_binding": pages[i].context["account_binding"]}, secure=True)
            self.assertEqual(response.url, callbacks[i])
        self.assertEqual(OneCChatIdentity.objects.filter(confirmed_at__isnull=False).count(), 2)
        self.assertFalse(self.fresh.posts)

    def test_changed_author_or_connection_prevents_automatic_return(self):
        path = self.confirm()
        callback = "https://chatgpt.com/c/synthetic-confirmed"
        self.peer_mapping.delete()
        self.mapping.onec_user_id = self.peer_author
        self.mapping.save(update_fields=["onec_user_id"])
        response = self.client.get(path, {"redirectUrl": callback}, secure=True)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["done"])
        self.assertIn("Нужен новый чат", response.context["message"])
        self.mapping.onec_user_id = self.author
        self.mapping.save(update_fields=["onec_user_id"])
        with override_settings(ONEC_MCP_DRAFT_USERNAME="different-draft-service"):
            response = self.client.get(path, {"redirectUrl": callback}, secure=True)
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.context["done"])
            self.assertIn("Нужен новый чат", response.context["message"])
        self.assertFalse(self.fresh.posts)

    def test_confirmation_link_does_not_reconnect_or_execute_pending_business_actions(self):
        tools = self.rpc("tools/list", {}).json()["result"]["tools"]
        links = set()
        for tool in tools:
            if tool["name"] == "get_chat_identity":
                self.assertEqual(tool["_meta"]["openai/outputTemplate"], WIDGET_URI)
                self.assertTrue(tool["_meta"]["openai/widgetAccessible"])
                self.assertEqual(tool["_meta"]["ui"], {"resourceUri": WIDGET_URI, "visibility": ["model", "app"]})
            else:
                self.assertNotIn("openai/outputTemplate", tool["_meta"])
                self.assertNotIn("openai/widgetAccessible", tool["_meta"])
                self.assertEqual(tool["_meta"]["ui"]["visibility"], ["model"])
            response = self.rpc("tools/call", {"name": tool["name"], "arguments": {},
                "_meta": {"openai/session": "chat-native", "openai/subject": "person-a"}})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["MCP-Protocol-Version"], "2025-11-25")
            payload = response.json()
            self.assertNotIn("error", payload)
            self.assertNotIn("WWW-Authenticate", response)
            result = payload["result"]
            self.assertEqual(result["isError"], tool["name"] != "get_chat_identity")
            links.add(self.confirmation_link(result))
        row = OneCChatIdentity.objects.get()
        self.assertEqual(len(links), 1)
        self.assertEqual(result["structuredContent"]["expires_at"], row.challenge_expires_at.isoformat())
        self.assertIsNone(row.confirmed_at)
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(self.fresh.posts)
        resources = self.rpc("resources/list", {}).json()["result"]["resources"]
        self.assertEqual([resource["uri"] for resource in resources], [WIDGET_URI])
        self.assertEqual(resources[0]["mimeType"], "text/html;profile=mcp-app")
        content = self.rpc("resources/read", {"uri": WIDGET_URI}).json()["result"]["contents"][0]
        self.assertEqual(content["mimeType"], "text/html;profile=mcp-app")
        self.assertIn("openExternal", content["text"])
        self.assertIn('data-confirmation-origin="' + SITE + '"', content["text"])
        self.assertIn("redirect_domains", content["_meta"]["openai/widgetCSP"])
        # Previously rendered cards can still resolve their template.
        previous = self.rpc("resources/read", {"uri": PREVIOUS_WIDGET_URI}).json()["result"]["contents"][0]
        self.assertEqual(previous["uri"], PREVIOUS_WIDGET_URI)
        self.assertEqual(previous["mimeType"], "text/html;profile=mcp-app")
        self.assertEqual(previous["text"], content["text"])
        legacy = self.rpc("resources/read", {"uri": LEGACY_WIDGET_URI}).json()["result"]["contents"][0]
        self.assertEqual(legacy["uri"], LEGACY_WIDGET_URI)
        self.assertEqual(legacy["mimeType"], "text/html+skybridge")
        self.assertNotIn("ticket", json.dumps(tools))
        self.client.force_login(self.actor)
        self.assertContains(self.client.get(reverse("onec_drafts_home")), "подтвердите личность")

    def test_protocol_negotiation_and_legacy_clients_never_bypass_chat_consent(self):
        for requested in ("2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28"):
            with self.subTest(requested=requested):
                expected = "2025-11-25" if requested == "2026-07-28" else requested
                response = self.rpc("initialize", {"protocolVersion": requested,
                    "clientInfo": {"name": "synthetic-client", "version": "1"},
                    "capabilities": {"elicitation": {"url": {}}}}, version=requested)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("WWW-Authenticate", response)
                result = response.json()["result"]
                self.assertEqual(result["protocolVersion"], expected)
                self.assertEqual(response["MCP-Protocol-Version"], expected)
                self.assertIn("host-provided return URL", result["instructions"])
                self.assertIn("Never construct a conversation URL from openai/session", result["instructions"])
                self.assertIn("Do not reconnect an already connected account", result["instructions"])
                self.assertIn("Do not switch to a browser", result["instructions"])
                blocked = self.rpc("tools/call", {"name": "create_1c_document", "arguments": self.doc,
                    "_meta": {"openai/session": "chat-version", "openai/subject": "person-a"}}, version=expected)
                self.assertEqual(blocked.status_code, 200)
                self.assertNotIn("WWW-Authenticate", blocked)
                self.confirmation_link(blocked.json()["result"])
        self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(self.fresh.posts)

    def test_widget_external_return_and_expired_link_refresh(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the host bridge contract")
        result = subprocess.run([node, str(Path(__file__).with_name("onec_chat_identity.widget.cjs"))],
            capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)


@override_settings(ONEC_MCP_DIRECT_DRAFTS_ENABLED=True, ONEC_MCP_CHAT_IDENTITY_ENABLED=True,
    SITE_URL=SITE, ADVISOR_FINANCE_MCP_AUTH_ISSUER=SITE,
    ONEC_ODATA_BASE_URL=BASE, ONEC_ODATA_USERNAME="reader", ONEC_ODATA_PASSWORD="test-read",
    ONEC_MCP_DRAFT_USERNAME="draft-service", ONEC_MCP_DRAFT_PASSWORD="test-write")
class ChatOAuthTests(TestCase):
    setUp = ChatIdentityTests.setUp
    map_user = ChatIdentityTests.map_user
    token = ChatIdentityTests.token
    rpc = ChatIdentityTests.rpc
    call = ChatIdentityTests.call
    confirmation_link = ChatIdentityTests.confirmation_link
    chat_scope = ChatIdentityTests.chat_scope
    start = ChatIdentityTests.start
    confirm = ChatIdentityTests.confirm

    def authorize_params(self, scope=None, **kwargs):
        scope = scope or self.chat_scope(self.call(**kwargs))
        return self.connection_params("service2.onec.drafts offline_access " + scope)

    def connection_params(self, scopes):
        verifier = "p" * 48
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return {"client_id": self.app.client_id, "redirect_uri": first_author.REDIRECT,
            "resource": SITE + "/mcp/1c-drafts", "response_type": "code", "state": "synthetic-step-up",
            "code_challenge_method": "S256", "code_challenge": challenge,
            "scope": scopes}

    def exchange(self, params, code, **extra):
        body = {"grant_type": "authorization_code", "client_id": self.app.client_id,
            "redirect_uri": first_author.REDIRECT, "resource": params["resource"],
            "code_verifier": "p" * 48, "code": code, **extra}
        return self.client.post("/oauth/finance/token", urlencode(body), content_type="application/x-www-form-urlencoded")

    def approve(self, user=None, params=None, **kwargs):
        params = params or self.authorize_params(**kwargs)
        self.client.force_login(user or self.peer)
        page = self.client.get("/oauth/finance/authorize", params, secure=True)
        self.assertEqual(page.status_code, 200)
        approved = self.client.post("/oauth/finance/authorize", {**params, "decision": "approve",
            "consent_binding": page.context["consent_binding"]}, secure=True)
        self.assertEqual(approved.status_code, 302)
        query = parse_qs(urlsplit(approved.url).query)
        self.assertEqual(query["state"], [params["state"]])
        self.assertEqual(query["iss"], [SITE])
        code, = query["code"]
        response = self.exchange(params, code)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json(), params, code

    def test_normal_connection_renews_after_expiry_without_another_name_prompt(self):
        metadata = self.client.get("/.well-known/oauth-protected-resource/mcp/1c-drafts").json()
        self.assertEqual(metadata["scopes_supported"], ["service2.onec.drafts", "offline_access"])
        params = self.connection_params(" ".join(metadata["scopes_supported"]))
        self.client.force_login(self.actor)
        consent = self.client.get("/oauth/finance/authorize", params, secure=True)
        self.assertContains(consent, "автоматически продлевать это подключение")
        tokens, _, _ = self.approve(user=self.actor, params=params)
        self.assertEqual(tokens["expires_in"], 1200)
        self.confirm(user=self.peer, token=tokens["access_token"])
        now = timezone.now()
        with patch("django.utils.timezone.now", return_value=now + timedelta(minutes=15)):
            self.assertEqual(self.call(token=tokens["access_token"])["structuredContent"]["employee_name"], "Сотрудник Б")
        with patch("django.utils.timezone.now", return_value=now + timedelta(minutes=21)):
            expired = self.rpc("tools/call", {"name": "get_chat_identity", "arguments": {}}, tokens["access_token"])
            self.assertEqual(expired.status_code, 401)
            body = {"grant_type": "refresh_token", "client_id": self.app.client_id, "resource": params["resource"],
                    "refresh_token": tokens["refresh_token"]}
            response = self.client.post("/oauth/finance/token", urlencode(body), content_type="application/x-www-form-urlencoded")
            self.assertEqual(response.status_code, 200, response.content)
            renewed = response.json()
            self.assertEqual(renewed["expires_in"], 1200)
            self.assertNotEqual(renewed["refresh_token"], tokens["refresh_token"])
            self.assertEqual(self.call(token=renewed["access_token"])["structuredContent"]["employee_name"], "Сотрудник Б")
            self.assertEqual(OneCChatIdentity.objects.count(), 1)
            self.confirmation_link(self.call(chat="other", token=renewed["access_token"]))
        self.assertFalse(self.fresh.posts)

    def test_basic_connection_never_gains_unapproved_refresh_access(self):
        params = self.connection_params("service2.onec.drafts")
        self.client.force_login(self.actor)
        consent = self.client.get("/oauth/finance/authorize", params, secure=True)
        self.assertNotContains(consent, "автоматически продлевать это подключение")
        tokens, _, _ = self.approve(user=self.actor, params=params)
        self.assertEqual(tokens["expires_in"], 1200)
        self.assertNotIn("refresh_token", tokens)

    def test_oauth_callback_preserves_original_grant_and_confirms_exact_chat_author(self):
        source = FinanceMcpAccessToken.objects.get(token_hash=hashlib.sha256(self.bearer.encode()).hexdigest())
        result, params, code = self.approve()
        token = result["access_token"]
        issued = FinanceMcpAccessToken.objects.get(token_hash=hashlib.sha256(token.encode()).hexdigest())
        self.assertNotEqual(issued.grant_id, source.grant_id)
        self.assertEqual(issued.grant.authorized_by_id, self.peer.pk)
        source.refresh_from_db()
        self.assertIsNone(source.revoked_at)
        self.assertEqual(source.grant.authorized_by_id, self.actor.pk)
        row = OneCChatIdentity.objects.get()
        self.assertEqual((row.grant_id, row.user_id), (source.grant_id, self.peer.pk))
        self.assertEqual(self.call(token=token)["structuredContent"]["employee_name"], "Сотрудник Б")
        self.assertFalse(self.fresh.posts)
        created = self.call("create_1c_document", self.doc, token=token)
        self.assertFalse(created["isError"], created)
        self.assertEqual(self.fresh.posts[-1][1][AUTHOR], self.peer_author)
        self.assertEqual(self.exchange(params, code).status_code, 400)

    def test_direct_consent_confirms_exact_chat_without_replacing_oauth_connection(self):
        rpc_params = {"name": "get_chat_identity", "arguments": {},
            "_meta": {"openai/session": "chat-a", "openai/subject": "person-a"}}
        blocked = self.rpc("tools/call", rpc_params)
        self.assertEqual(blocked.status_code, 200)
        self.assertNotIn("WWW-Authenticate", blocked)
        self.assertFalse(blocked.json()["result"]["isError"])
        url = self.confirmation_link(blocked.json()["result"])
        original_token = FinanceMcpAccessToken.objects.get(token_hash=hashlib.sha256(self.bearer.encode()).hexdigest())
        original_scopes = list(original_token.scopes)
        original_grant = original_token.grant_id
        token_count = FinanceMcpAccessToken.objects.count()
        self.client.force_login(self.peer)
        page = self.client.get(url, secure=True)
        self.assertContains(page, "Разрешить доступ")
        self.assertContains(page, "Сотрудник Б")
        self.assertNotContains(page, "Подключить черновики 1С")
        self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(self.fresh.posts)
        consent = self.client.post(url, {"account_binding": page.context["account_binding"]}, secure=True)
        self.assertContains(consent, "Личность подтверждена только для этого чата")
        self.assertContains(consent, "Готово")
        confirmed = self.rpc("tools/call", rpc_params)
        self.assertEqual(confirmed.status_code, 200)
        self.assertNotIn("WWW-Authenticate", confirmed)
        self.assertEqual(confirmed.json()["result"]["structuredContent"],
            {"status": "confirmed", "employee_name": "Сотрудник Б"})
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(self.fresh.posts)
        original_token.refresh_from_db()
        self.assertEqual((original_token.grant_id, original_token.scopes), (original_grant, original_scopes))
        self.assertEqual(original_token.grant.authorized_by_id, self.actor.pk)
        self.assertEqual(FinanceMcpAccessToken.objects.count(), token_count)
        self.confirmation_link(self.call(chat="unconfirmed-other-chat"))
        self.confirmation_link(self.call(subject="another-person"))

        # A business validation error must not restart OAuth after confirmation.
        invalid = self.rpc("tools/call", {**rpc_params, "name": "unknown_tool"})
        self.assertEqual(invalid.status_code, 200)
        self.assertNotIn("WWW-Authenticate", invalid)
        self.assertTrue(invalid.json()["result"]["isError"])
        self.assertNotIn("_meta", invalid.json()["result"])

    def test_bridge_never_inherits_sibling_chats_or_another_subject(self):
        result, _, _ = self.approve()
        token = result["access_token"]
        for args in ({"chat": "other"}, {"subject": "other"}):
            self.chat_scope(self.call(token=token, **args))
        self.assertEqual(OneCChatIdentity.objects.filter(confirmed_at__isnull=False).count(), 1)
        self.assertFalse(self.fresh.posts)

    def test_scope_cannot_transfer_original_grant_or_another_employee_identity(self):
        result, _, _ = self.approve()
        token = result["access_token"]
        issued = FinanceMcpAccessToken.objects.get(token_hash=hashlib.sha256(token.encode()).hexdigest())
        issued.grant.authorized_by = self.actor
        issued.grant.save(update_fields=["authorized_by"])
        self.chat_scope(self.call(token=token))
        self.assertFalse(self.fresh.posts)

    def test_bridge_requires_scope_in_both_token_and_grant_and_live_original_grant(self):
        result, _, _ = self.approve()
        token = result["access_token"]
        issued = FinanceMcpAccessToken.objects.get(token_hash=hashlib.sha256(token.encode()).hexdigest())
        for target in (issued, issued.grant):
            scopes = list(target.scopes)
            target.scopes = [s for s in scopes if not s.startswith(chat_oauth.SCOPE_PREFIX)]
            target.save(update_fields=["scopes"])
            self.confirmation_link(self.call(token=token))
            self.assertTrue(self.call("create_1c_document", self.doc, token=token)["isError"])
            target.scopes = scopes
            target.save(update_fields=["scopes"])
        row = OneCChatIdentity.objects.filter(confirmed_at__isnull=False).get()
        row.grant.revoked_at = timezone.now()
        row.grant.save(update_fields=["revoked_at"])
        self.confirmation_link(self.call(token=token))
        self.assertTrue(self.call("create_1c_document", self.doc, token=token)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_confirmed_scope_refresh_outlives_challenge_and_source_access_token(self):
        result, _, _ = self.approve()
        OneCChatIdentity.objects.update(challenge_expires_at=timezone.now()-timedelta(minutes=1))
        FinanceMcpAccessToken.objects.filter(token_hash=hashlib.sha256(self.bearer.encode()).hexdigest()).update(
            expires_at=timezone.now()-timedelta(seconds=1))
        body = {"grant_type": "refresh_token", "client_id": self.app.client_id,
            "resource": SITE + "/mcp/1c-drafts", "refresh_token": result["refresh_token"], "scope": result["scope"]}
        refreshed = self.client.post("/oauth/finance/token", urlencode(body), content_type="application/x-www-form-urlencoded")
        self.assertEqual(refreshed.status_code, 200, refreshed.content)
        self.assertEqual(self.call(token=refreshed.json()["access_token"])["structuredContent"]["employee_name"], "Сотрудник Б")

    def test_pending_link_preserves_existing_offline_permission_without_oauth_step_up(self):
        source = FinanceMcpAccessToken.objects.get(token_hash=hashlib.sha256(self.bearer.encode()).hexdigest())
        source.scopes.append("offline_access")
        source.save(update_fields=["scopes"])
        source.grant.scopes.append("offline_access")
        source.grant.save(update_fields=["scopes"])
        original_grant_scopes = list(source.grant.scopes)
        self.confirmation_link(self.call())
        source.refresh_from_db()
        self.assertEqual(source.scopes, ["service2.onec.drafts", "offline_access"])
        self.assertEqual(source.grant.scopes, original_grant_scopes)

    def test_oauth_page_uses_shared_style_and_same_origin_csrf_with_account_binding(self):
        params = self.authorize_params()
        browser = Client(enforce_csrf_checks=True, HTTP_HOST=urlsplit(SITE).netloc)
        browser.force_login(self.peer)
        path = "/oauth/finance/authorize"
        page = browser.get(path, params, secure=True)
        self.assertTemplateUsed(page, "pool_service/base.html")
        self.assertContains(page, "Разрешить доступ")
        self.assertContains(page, "Сотрудник Б")
        self.assertEqual(page["Referrer-Policy"], "same-origin")
        form = {**params, "decision": "approve", "consent_binding": page.context["consent_binding"],
            "csrfmiddlewaretoken": browser.cookies["csrftoken"].value}
        self.assertEqual(browser.post(path, form, secure=True).status_code, 403)
        self.assertEqual(browser.post(path, form, secure=True, HTTP_ORIGIN="https://evil.example").status_code, 403)
        self.assertEqual(browser.post(path, form, secure=True, HTTP_REFERER=SITE+path).status_code, 302)
        self.assertFalse(self.fresh.posts)

    def test_oauth_rejects_account_switch_cancel_and_repeated_approval(self):
        from pool_service.models import FinanceMcpGrant
        params = self.authorize_params()
        self.client.force_login(self.actor)
        page = self.client.get("/oauth/finance/authorize", params)
        count = FinanceMcpGrant.objects.count()
        self.client.force_login(self.peer)
        rejected = self.client.post("/oauth/finance/authorize", {**params, "decision": "approve",
            "consent_binding": page.context["consent_binding"]})
        self.assertIn("error=access_denied", rejected.url)
        self.assertEqual(FinanceMcpGrant.objects.count(), count)
        self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)
        page = self.client.get("/oauth/finance/authorize", params)
        form = {**params, "decision": "deny", "consent_binding": page.context["consent_binding"]}
        self.assertIn("error=access_denied", self.client.post("/oauth/finance/authorize", form).url)
        form["decision"] = "approve"
        self.assertIn("code=", self.client.post("/oauth/finance/authorize", form).url)
        self.assertEqual(self.client.post("/oauth/finance/authorize", form).status_code, 400)
        self.assertEqual(FinanceMcpGrant.objects.count(), count+1)
        self.assertFalse(self.fresh.posts)

    def test_authorization_code_failure_rolls_back_chat_confirmation(self):
        from pool_service.operations_mcp_auth import OperationsMcpOAuthError
        params = self.authorize_params()
        self.client.force_login(self.peer)
        page = self.client.get("/oauth/finance/authorize", params)
        with patch("pool_service.operations_mcp_auth._issue_authorization_code",
                side_effect=OperationsMcpOAuthError("access_denied", "changed")):
            response = self.client.post("/oauth/finance/authorize", {**params, "decision": "approve",
                "consent_binding": page.context["consent_binding"]})
        self.assertIn("error=access_denied", response.url)
        self.assertIsNone(OneCChatIdentity.objects.get().confirmed_at)

    def test_scope_union_selects_one_pending_and_does_not_copy_previous_permissions(self):
        result, old, _ = self.approve()
        pending = self.chat_scope(self.call(token=result["access_token"], chat="second"))
        params = self.authorize_params(scope=pending)
        params["scope"] += " " + next(s for s in old["scope"].split() if s.startswith(chat_oauth.SCOPE_PREFIX))
        second, _, _ = self.approve(user=self.actor, params=params)
        self.assertEqual([s for s in second["scope"].split() if s.startswith(chat_oauth.SCOPE_PREFIX)], [pending])
        self.assertEqual(self.call(token=second["access_token"], chat="second")["structuredContent"]["employee_name"], "Сотрудник А")
        self.confirmation_link(self.call(token=second["access_token"]))
        self.assertTrue(self.call("create_1c_document", self.doc, token=second["access_token"])["isError"])
        self.assertFalse(self.fresh.posts)

    def test_ambiguous_expired_and_tampered_scopes_never_authorize(self):
        first = self.chat_scope(self.call())
        second = self.chat_scope(self.call(chat="second"))
        self.client.force_login(self.peer)
        for scope in (first + " " + second, first[:-1] + ("A" if first[-1] != "A" else "B")):
            response = self.client.get("/oauth/finance/authorize", self.authorize_params(scope=scope))
            self.assertEqual(response.status_code, 400)
        OneCChatIdentity.objects.update(challenge_expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.client.get("/oauth/finance/authorize", self.authorize_params(scope=first)).status_code, 400)
        self.assertFalse(OneCChatIdentity.objects.filter(confirmed_at__isnull=False).exists())
        self.assertFalse(self.fresh.posts)


@override_settings(ONEC_MCP_DIRECT_DRAFTS_ENABLED=True, ONEC_MCP_CHAT_IDENTITY_ENABLED=True,
    SITE_URL=SITE, ADVISOR_FINANCE_MCP_AUTH_ISSUER=SITE,
    ONEC_ODATA_BASE_URL=BASE, ONEC_ODATA_USERNAME="reader", ONEC_ODATA_PASSWORD="test-read",
    ONEC_MCP_DRAFT_USERNAME="draft-service", ONEC_MCP_DRAFT_PASSWORD="test-write")
class ChatIdentityLockTests(TransactionTestCase):
    setUp = ChatIdentityTests.setUp
    map_user = ChatIdentityTests.map_user
    token = ChatIdentityTests.token
    rpc = ChatIdentityTests.rpc
    call = ChatIdentityTests.call
    start = ChatIdentityTests.start
    confirmation_link = ChatIdentityTests.confirmation_link
    chat_scope = ChatIdentityTests.chat_scope
    connection_params = ChatOAuthTests.connection_params

    @skipUnlessDBFeature("has_select_for_update_nowait")
    def test_concurrent_oauth_approval_issues_only_one_new_grant(self):
        from pool_service.models import FinanceMcpGrant, FinanceMcpAuthorizationCode
        from pool_service.operations_mcp_auth import ONEC_DRAFTS, OperationsMcpOAuthError
        from pool_service.operations_mcp_auth import validate_authorization_request, issue_authorization_code
        authorization = validate_authorization_request(ChatOAuthTests.authorize_params(self), ONEC_DRAFTS)
        before = FinanceMcpGrant.objects.count()
        barrier, outcomes = Barrier(2), []

        def approve_in_connection():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                code = issue_authorization_code(authorization=dict(authorization), user=self.peer, policy=ONEC_DRAFTS)
                outcomes.append(("code", code))
            except OperationsMcpOAuthError as exc:
                outcomes.append(("error", exc.error))
            except Exception as exc:
                outcomes.append(("unexpected", type(exc).__name__))
            finally:
                close_old_connections()

        threads = [Thread(target=approve_in_connection) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sorted(kind for kind, _ in outcomes), ["code", "error"], outcomes)
        self.assertIn(("error", "access_denied"), outcomes)
        self.assertEqual(FinanceMcpGrant.objects.count(), before+1)
        self.assertEqual(FinanceMcpAuthorizationCode.objects.count(), 1)
        self.assertEqual(OneCChatIdentity.objects.get().user_id, self.peer.pk)
        self.assertFalse(self.fresh.posts)

    @skipUnlessDBFeature("has_select_for_update_nowait")
    def test_cross_grant_confirmation_locks_org_first_and_observes_revocation(self):
        self.start(token=self.token(actor=self.peer))
        row = OneCChatIdentity.objects.get()
        token = identity.confirmation_token(row)
        waiting, failures = Event(), []

        def observe(execute, sql, params, many, context):
            if "FOR UPDATE" in sql and "pool_service_organization" in sql:
                waiting.set()
            return execute(sql, params, many, context)

        def confirm_in_connection():
            close_old_connections()
            try:
                with connection.execute_wrapper(observe):
                    identity.confirm(token, self.actor)
            except Exception as exc:
                failures.append(exc)
            finally:
                connection.close()

        worker = Thread(target=confirm_in_connection, daemon=True)
        try:
            with transaction.atomic():
                Organization.objects.select_for_update().get(pk=self.org.pk)
                owner_grant = FinanceMcpAccessToken.objects.get(
                    token_hash=hashlib.sha256(self.bearer.encode()).hexdigest()).grant
                type(row.grant).objects.select_for_update().select_related(
                    "client__principal", "principal", "authorized_by").get(pk=owner_grant.pk)
                worker.start()
                self.assertTrue(waiting.wait(10), "Confirmation never reached its lock")
                # The other grant/user cannot be held before waiting on this org.
                grant = type(row.grant).objects.select_for_update(nowait=True).select_related(
                    "client__principal", "principal", "authorized_by").get(pk=row.grant_id)
                grant.revoked_at = timezone.now()
                grant.save(update_fields=["revoked_at"])
        finally:
            worker.join(15)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(failures), 1, failures)
        self.assertIsInstance(failures[0], DraftUnavailable)
        row.refresh_from_db()
        self.assertIsNone(row.confirmed_at)
