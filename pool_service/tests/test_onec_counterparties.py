import json
from unittest.mock import patch
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from pool_service.onec_draft_models import OneCDraftRequest, OneCWriteFence
from pool_service.services import onec_counterparties as parties
from pool_service.services import onec_write_requests as writes
from pool_service.services.onec_write_connection import FreshWriter, WriteError, integration_config
from . import test_onec_chat_identity as chat
from . import test_onec_first_author as first
from . import test_onec_writes as base

# Synthetic identifiers with calculated check digits; no company data in fixtures.
def synthetic_inn(prefix, ip=False):
    weights = [(2, 4, 10, 3, 5, 9, 4, 6, 8)] if not ip else [
        (7, 2, 4, 10, 3, 5, 9, 4, 6, 8), (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)]
    value = prefix
    for w in weights:
        value += str(sum(int(c)*factor for c, factor in zip(value, w)) % 11 % 10)
    return value


class PartyFresh(first.DraftFresh):
    after_post = None

    def seed(self, entity, **data):
        if entity == parties.PARTIES:
            data = {"Code": "CP-001", "IsFolder": False, "Недействителен": False,
                    "ИНН": "", "КПП": "", "ВидКонтрагента": parties.LEGAL,
                    "НаименованиеПолное": "Тестовый контрагент", "Покупатель": False, "Поставщик": False, **data}
        return super().seed(entity, **data)

    def open(self, request, timeout):
        response = super().open(request, timeout)
        path = unquote(urlsplit(request.full_url).path).split("/")[-1]
        if request.get_method() == "POST" and path == parties.PARTIES and self.after_post:
            self.after_post(self.objects[path][-1])
        return response


@override_settings(ONEC_MCP_DIRECT_DRAFTS_ENABLED=True, ONEC_MCP_CHAT_IDENTITY_ENABLED=True,
    SITE_URL=chat.SITE, ADVISOR_FINANCE_MCP_AUTH_ISSUER=chat.SITE,
    ONEC_ODATA_BASE_URL=base.BASE, ONEC_ODATA_USERNAME="reader", ONEC_ODATA_PASSWORD="test-read",
    ONEC_MCP_DRAFT_USERNAME="draft-service", ONEC_MCP_DRAFT_PASSWORD="test-write")
class CounterpartyTests(TestCase):
    token = chat.ChatIdentityTests.token
    map_user = chat.ChatIdentityTests.map_user
    rpc = chat.ChatIdentityTests.rpc
    call = chat.ChatIdentityTests.call
    confirmation_link = chat.ChatIdentityTests.confirmation_link
    start = chat.ChatIdentityTests.start
    confirm = chat.ChatIdentityTests.confirm

    def setUp(self):
        row_type = "Catalog_Контрагенты_КонтактнаяИнформация_RowType"
        self.enterContext(patch.dict(base.SCHEMA, {
            parties.PARTIES: {**base.CAT, **parties.HEADER_TYPES, "Code": base.S,
                             "КонтактнаяИнформация": "Collection(StandardODATA." + row_type + ")"},
            parties.COUNTRIES: {**base.CAT, "Code": base.S, "КодАльфа2": base.S},
            parties.CONTACT_KINDS: {**base.CAT, "IsFolder": base.B, "Тип": base.S,
                                   "ИмяПредопределенногоВида": base.S, "ИмяГруппы": base.S},
        }))
        original_xml = base.xml_schema
        self.enterContext(patch("pool_service.tests.test_onec_chat_identity.xml_schema",
                                side_effect=lambda: original_xml({row_type: parties.CONTACT_TYPES})))
        self.enterContext(patch("pool_service.tests.test_onec_first_author.DraftFresh", PartyFresh))
        chat.ChatIdentityTests.setUp(self)
        self.country = self.fresh.seed(parties.COUNTRIES, Code="643", КодАльфа2="RU", Description="Россия")
        for name, kind in parties.CONTACTS.values():
            self.fresh.seed(parties.CONTACT_KINDS, IsFolder=False, Тип=kind,
                            ИмяПредопределенногоВида=name, ИмяГруппы="СправочникКонтрагенты")
        self.data = {"name": "ООО Тестовая запись", "full_name": "Общество с ограниченной ответственностью Тестовая запись",
                     "party_type": parties.LEGAL, "inn": synthetic_inn("990000001"), "kpp": "990001001",
                     "role": "ПокупательИПоставщик", "legal_address": "Тестовый адрес из документа",
                     "email": "synthetic@example.test", "phone": "+7 (000) 000-00-01",
                     "source": "Синтетический договор TEST-1"}
        self.confirm()

    def preview(self, **changes):
        result = self.call("request_counterparty", {**self.data, **changes})
        self.assertFalse(result["isError"], result)
        content = result["structuredContent"]
        return {key: content[key] for key in ("request_id", "confirmation_digest")}, content

    def create(self, args):
        return self.call("create_1c_counterparty", args)

    def test_create_contacts_readback_retry_and_order_use_the_same_party(self):
        args, preview = self.preview()
        self.assertEqual(preview["counterparty"]["source"], self.data["source"])
        self.assertFalse(self.fresh.posts)
        self.assertNotIn("body", preview)
        response = self.create(args)
        self.assertFalse(response["isError"], response)
        result = response["structuredContent"]["results"][0]
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["document_counterparty"], self.data["inn"] + "/" + self.data["kpp"])
        body = self.fresh.posts[0][1]
        self.assertTrue(body["Покупатель"] and body["Поставщик"])
        self.assertFalse(body["ВестиРасчетыПоДоговорам"])
        self.assertEqual(body["СтранаРегистрации_Key"], self.country)
        self.assertEqual(len(body["КонтактнаяИнформация"]), 3)
        self.assertEqual(json.loads(body["КонтактнаяИнформация"][0]["Значение"])["value"], self.data["legal_address"])
        self.assertFalse(self.create(args)["isError"])
        self.assertEqual(len(self.fresh.posts), 1)
        order = self.call("create_1c_document", {**self.doc, "counterparty": result["document_counterparty"]})
        self.assertFalse(order["isError"], order)
        self.assertEqual(self.fresh.posts[1][1]["Контрагент_Key"], result["ref_key"])
        self.assertFalse(self.fresh.posts[1][1]["Posted"])
        detail = self.client.get(reverse("onec_drafts_detail", args=[args["request_id"]]))
        self.assertContains(detail, self.data["full_name"])
        self.assertContains(detail, self.data["legal_address"])
        self.assertTrue(detail.context["history_only"])

    def test_ip_uses_person_type_without_kpp(self):
        data = {**self.data, "party_type": parties.IP, "inn": synthetic_inn("9900000001", True),
                "kpp": "", "person_name": "Тестовый Предприниматель Пример", "role": "Поставщик"}
        args, _ = self.preview(**data)
        response = self.create(args)
        self.assertFalse(response["isError"], response)
        body = self.fresh.posts[0][1]
        self.assertEqual(body["ЮридическоеФизическоеЛицо"], "ФизическоеЛицо")
        self.assertEqual(body["ВидКонтрагента"], parties.IP)
        self.assertEqual(body["ФИО"], data["person_name"])
        self.assertEqual(body["КПП"], "")

    def test_required_fields_checksums_and_untrusted_fields_fail_before_writes(self):
        invalid = [{"kpp": ""}, {"inn": "9900000010"}, {"inn": 9900000010}, {"legal_address": ""},
                   {"source": ""}, {"phone": "not-a-phone"}, {"email": "broken"}, {"ogrn": "0000000000000"},
                   {"party_type": parties.IP}, {"party_type": "ФизическоеЛицо"}, {"role": "unknown"},
                   {"name": "x"*101}, {"legal_address": "address\nother"}, {"fields": {"Posted": True}},
                   {"bank_account": "unapproved"}, {"person_name": "cannot-be-company-person"}]
        for values in invalid:
            with self.subTest(values=values):
                self.assertTrue(self.call("request_counterparty", {**self.data, **values})["isError"])
        self.assertFalse(self.fresh.posts)
        self.assertFalse(OneCWriteFence.objects.exists())

    def test_ip_falsey_non_string_kpp_is_a_controlled_validation_error(self):
        for value in (None, False, 0, [], {}):
            with self.subTest(value=value):
                result = self.call("request_counterparty", {**self.data, "party_type": parties.IP,
                    "inn": synthetic_inn("9900000001", True), "person_name": "Тестовый Предприниматель",
                    "kpp": value})
                self.assertTrue(result["isError"])
                self.assertEqual(result["structuredContent"]["status"], "operation_blocked")
        self.assertFalse(OneCDraftRequest.objects.exists())
        self.assertFalse(OneCWriteFence.objects.exists())
        self.assertFalse(self.fresh.posts)

    def test_existing_party_is_reused_and_not_overwritten(self):
        writer = FreshWriter(integration_config())
        body = parties.payload(writer, parties.intent(self.data))
        key = self.fresh.seed(parties.PARTIES, **body)
        self.fresh.objects[parties.PARTIES][-1]["НаименованиеПолное"] = "Ранее введённое полное название"
        args, preview = self.preview()
        self.assertEqual(preview["existing"]["ref_key"], key)
        response = self.create(args)
        self.assertFalse(response["isError"], response)
        self.assertEqual(response["structuredContent"]["results"][0]["status"], "exists")
        self.assertFalse(self.fresh.posts)
        self.assertEqual(self.fresh.objects[parties.PARTIES][-1]["НаименованиеПолное"], "Ранее введённое полное название")

    def test_ambiguity_inactive_and_role_conflicts_fail_closed(self):
        body = parties.payload(FreshWriter(integration_config()), parties.intent(self.data))
        key = self.fresh.seed(parties.PARTIES, **body)
        remote = self.fresh.objects[parties.PARTIES][-1]
        for field, value in (("DeletionMark", True), ("Недействителен", True), ("Покупатель", False),
                             ("ВидКонтрагента", parties.IP), ("IsFolder", True)):
            old = remote[field]
            remote[field] = value
            self.assertTrue(self.call("request_counterparty", self.data)["isError"], field)
            remote[field] = old
        self.fresh.seed(parties.PARTIES, **body)
        self.assertTrue(self.call("request_counterparty", self.data)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_digest_chat_kind_and_expiry_are_checked(self):
        args, _ = self.preview()
        self.assertTrue(self.create({**args, "confirmation_digest": "bad"})["isError"])
        self.assertTrue(self.call("create_1c_nomenclature", args)["isError"])
        self.confirm(chat="second-chat")
        self.assertTrue(self.call("create_1c_counterparty", args, chat="second-chat")["isError"])
        OneCDraftRequest.objects.filter(pk=args["request_id"]).update(expires_at=timezone.now())
        self.assertTrue(self.create(args)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_revocation_and_tampered_plan_cannot_write(self):
        args, _ = self.preview()
        row = OneCDraftRequest.objects.get(pk=args["request_id"])
        row.card_plan[0]["body"]["ИНН"] = synthetic_inn("990000002")
        row.save(update_fields=["card_plan"])
        self.assertTrue(self.create(args)["isError"])
        args, _ = self.preview()
        self.mapping.status = "excluded"
        self.mapping.save(update_fields=["status"])
        self.assertTrue(self.create(args)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_reference_change_after_approval_prevents_write(self):
        args, _ = self.preview()
        self.fresh.objects[parties.CONTACT_KINDS][0]["Ref_Key"] = str(uuid4())
        self.assertTrue(self.create(args)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_lost_response_with_assigned_key_is_reconciled_without_another_post(self):
        args, _ = self.preview()
        self.fresh.assigned_key = True
        self.fresh.lose_response = True
        self.assertTrue(self.create(args)["isError"])
        self.assertTrue(self.call("request_counterparty", self.data)["isError"])
        self.fresh.lose_response = False
        response = self.create(args)
        self.assertFalse(response["isError"], response)
        self.assertEqual(len(self.fresh.posts), 1)
        self.assertFalse(self.create(args)["isError"])

    def test_missing_remote_result_never_resubmits_even_after_access_denial(self):
        args, _ = self.preview()
        self.fresh.deny_post = True
        self.assertTrue(self.create(args)["isError"])
        self.fresh.deny_post = False
        self.assertTrue(self.create(args)["isError"])
        self.assertEqual(len(self.fresh.posts), 1)
        self.assertTrue(self.call("request_counterparty", self.data)["isError"])

    def test_mismatch_is_sticky_and_cannot_be_cleared_by_a_retry(self):
        args, _ = self.preview()
        self.fresh.after_post = lambda row: row["КонтактнаяИнформация"][0].update(Представление="Другой адрес")
        self.assertTrue(self.create(args)["isError"])
        remote = self.fresh.objects[parties.PARTIES][-1]
        remote["КонтактнаяИнформация"][0]["Представление"] = self.data["legal_address"]
        self.assertTrue(self.create(args)["isError"])
        self.assertTrue(OneCWriteFence.objects.get().mismatch)
        self.assertEqual(len(self.fresh.posts), 1)

    def test_equivalent_contact_json_serialization_is_accepted(self):
        args, _ = self.preview()
        def reformat(row):
            for contact in row["КонтактнаяИнформация"]:
                contact["Значение"] = json.dumps(json.loads(contact["Значение"]), sort_keys=True, indent=2)
        self.fresh.after_post = reformat
        self.assertFalse(self.create(args)["isError"])

    def test_malformed_remote_contact_key_returns_unconfirmed_not_server_error(self):
        args, _ = self.preview()
        self.fresh.after_post = lambda row: row["КонтактнаяИнформация"][0].update(Вид_Key=[])
        result = self.create(args)
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["results"][0]["status"], "unconfirmed")
        self.assertTrue(OneCWriteFence.objects.get().mismatch)

    def test_card_created_between_preview_and_post_is_not_duplicated(self):
        args, _ = self.preview()
        original = writes._claim
        def race(*values, **kwargs):
            result = original(*values, **kwargs)
            self.fresh.seed(parties.PARTIES, **parties.payload(FreshWriter(integration_config()), parties.intent(self.data)))
            return result
        with patch.object(writes, "_claim", side_effect=race):
            response = self.create(args)
        self.assertFalse(response["isError"], response)
        self.assertEqual(response["structuredContent"]["results"][0]["status"], "exists")
        self.assertFalse(self.fresh.posts)
        self.assertTrue(OneCWriteFence.objects.get().is_existing)
        self.assertFalse(self.create(args)["isError"])

    def test_hourly_write_limit_applies_to_counterparties(self):
        args, _ = self.preview()
        with override_settings(ONEC_MCP_WRITE_HOURLY_LIMIT=0):
            self.assertTrue(self.create(args)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_transport_rejects_arbitrary_catalog_fields(self):
        writer = FreshWriter(integration_config())
        body = {"Ref_Key": str(uuid4()), **parties.payload(writer, parties.intent(self.data))}
        with self.assertRaises(WriteError):
            writer.create(parties.PARTIES, {**body, "Posted": True})
        self.assertFalse(self.fresh.posts)
