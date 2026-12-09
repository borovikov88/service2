"""Synthetic MCP sales: explicit VAT, immutable snapshots and uncertain writes."""
from decimal import Decimal
from unittest.mock import patch
from xml.etree import ElementTree as ET

from django.test import TestCase, override_settings

from pool_service.onec_draft_models import OneCDraftRequest
from pool_service.services import onec_write_requests as writes
from pool_service.services.onec_trade_tax import POLICY
from pool_service.services.onec_trade_contracts import CONTRACTS
from pool_service.tests import test_onec_chat_identity as chat_tests
from pool_service.tests.test_onec_trade_tax import CUSTOMER_ORDER, CUSTOMER_STOCK, CUSTOMER_STOCK_ROW
from pool_service.tests.test_onec_writes import BASE, SCHEMA, ORDER, VAT_RATES, SUPPLIER, CAT, G, S, B, D, xml_schema


def sales_schema():
    root = ET.fromstring(xml_schema({CUSTOMER_STOCK_ROW: CUSTOMER_STOCK}))
    edm = chat_tests.EDM
    for entity in (ORDER, CUSTOMER_ORDER):
        node = root.find(f"{edm}EntityType[@Name='{entity}']")
        name = entity + "Author"
        ET.SubElement(node, edm + "NavigationProperty", Name="Автор", Relationship="StandardODATA." + name,
                      FromRole="Document", ToRole="User")
        link = ET.SubElement(root, edm + "Association", Name=name)
        ET.SubElement(link, edm + "End", Role="Document", Type="StandardODATA." + entity, Multiplicity="*")
        ET.SubElement(link, edm + "End", Role="User", Type="StandardODATA." + chat_tests.USERS, Multiplicity="0..1")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@override_settings(ONEC_MCP_DIRECT_DRAFTS_ENABLED=True, ONEC_MCP_CHAT_IDENTITY_ENABLED=True,
    SITE_URL=chat_tests.SITE, ADVISOR_FINANCE_MCP_AUTH_ISSUER=chat_tests.SITE,
    ONEC_ODATA_BASE_URL=BASE, ONEC_ODATA_USERNAME="reader", ONEC_ODATA_PASSWORD="test-read",
    ONEC_MCP_DRAFT_USERNAME="draft-service", ONEC_MCP_DRAFT_PASSWORD="test-write")
class ExplicitSalesVatMcpTests(TestCase):
    token = chat_tests.ChatIdentityTests.token
    map_user = chat_tests.ChatIdentityTests.map_user
    rpc = chat_tests.ChatIdentityTests.rpc
    call = chat_tests.ChatIdentityTests.call
    confirmation_link = chat_tests.ChatIdentityTests.confirmation_link
    start = chat_tests.ChatIdentityTests.start
    confirm = chat_tests.ChatIdentityTests.confirm

    def setUp(self):
        self.enterContext(patch.dict(SCHEMA, {
            POLICY: {"Period": D, "Организация_Key": G, "ПрименяетсяОсвобождениеОтУплатыНДС": B,
                     "СтавкаНалогообложенияПриУСН": S},
            CUSTOMER_ORDER: {**SCHEMA[ORDER], "Автор_Key": G,
                            "Запасы": f"Collection(StandardODATA.{CUSTOMER_STOCK_ROW})"},
            CUSTOMER_ORDER + "_Запасы": {"Ref_Key": G, **CUSTOMER_STOCK},
            CONTRACTS: {**CAT, "Owner": S, "Owner_Type": S, "Организация_Key": G, "ВалютаРасчетов_Key": G, "Недействителен": B,
                        "ВидДоговора": S, "ДатаДоговора": D, "СрокДействия": D},
        }))
        chat_tests.ChatIdentityTests.setUp(self)
        self.fresh.enable_retail_prices()
        self.enterContext(patch("pool_service.tests.test_onec_writes.xml_schema", side_effect=sales_schema))
        for rate in (5, 22):
            self.fresh.seed(VAT_RATES, Description=str(rate) + "%", Ставка=str(rate), Расчетная=False,
                            НеОблагается=False, ВидСтавкиНДС="Общая")
        self.args = {"document_type": "ЗаказПокупателя", "organization": "Организация", "counterparty": "Поставщик",
                     "fields": {"Date": "2026-12-01T12:00:00"}, "currency": "RUB",
                     "tax": {"price_includes_vat": True, "default_rate": "22",
                             "expected_total": "122", "expected_vat": "22"},
                     "lines": [{"item": "Товар", "article": "001", "quantity": "2", "price": "61"}]}

    def add_conflicting_policy(self):
        self.fresh.seed(POLICY, Period="2026-01-01T00:00:00", Организация_Key=self.fresh.organ,
                        ПрименяетсяОсвобождениеОтУплатыНДС=False, СтавкаНалогообложенияПриУСН="ПониженнаяУСН")

    def add_contract(self):
        self.fresh.objects[SUPPLIER][0]["ВестиРасчетыПоДоговорам"] = True
        return self.fresh.seed(CONTRACTS, Owner=self.fresh.supplier, Owner_Type="StandardODATA." + SUPPLIER,
            Организация_Key=self.fresh.organ, ВалютаРасчетов_Key=self.fresh.currency, Недействителен=False,
            ВидДоговора="СПокупателем", ДатаДоговора="0001-01-01T00:00:00", СрокДействия="0001-01-01T00:00:00")

    def no_vat(self):
        self.args["tax"].update(default_rate="Без НДС", expected_vat="0")

    def test_explicit_no_vat_auto_contract_and_uncertain_retry_preserve_original(self):
        self.confirm()
        self.no_vat()
        contract = self.add_contract()
        self.fresh.lose_response = True
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        snapshot = OneCDraftRequest.objects.get(kind="document").document_snapshot
        self.assertEqual(snapshot["trade_contract_source"]["ref_key"], contract)
        self.assertEqual(snapshot["sales_vat_source"], "explicit_no_vat")
        self.fresh.objects[CONTRACTS][0]["Недействителен"] = True
        self.add_conflicting_policy()
        result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        receipt = result["structuredContent"]["results"][0]
        self.assertEqual(receipt["sales_vat_source"], "explicit_no_vat")
        self.assertEqual(Decimal(receipt["amounts"]["vat"]), 0)
        self.assertFalse(receipt["posted"])
        self.assertEqual(receipt["author_ref_key"], self.author)
        self.assertEqual(self.fresh.posts[0][1]["Договор_Key"], contract)
        self.assertEqual(len(self.fresh.posts), 1)

    def test_policy_or_contract_changed_after_snapshot_blocks_no_vat_first_post(self):
        self.confirm()
        self.no_vat()
        original = writes._document_snapshot
        def changed_policy(*args, **kwargs):
            result = original(*args, **kwargs)
            self.add_conflicting_policy()
            return result
        with patch.object(writes, "_document_snapshot", side_effect=changed_policy):
            blocked = self.call("create_1c_document", self.args)
        self.assertTrue(blocked.get("isError"), blocked)
        self.assertNotIn("_meta", blocked)
        self.assertEqual(self.call()["structuredContent"]["status"], "confirmed")
        self.fresh.objects[POLICY].clear()
        self.args["details"] = "Другой синтетический запрос с договором"
        self.add_contract()
        def changed_contract(*args, **kwargs):
            result = original(*args, **kwargs)
            self.add_contract()
            return result
        with patch.object(writes, "_document_snapshot", side_effect=changed_contract):
            blocked = self.call("create_1c_document", self.args)
        self.assertTrue(blocked.get("isError"), blocked)
        self.assertIn("несколько", str(blocked))
        self.assertFalse(self.fresh.posts)

    def test_confirmed_author_explicit_source_amounts_and_idempotent_readback(self):
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.assertFalse(self.fresh.posts)
        self.confirm()
        result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        receipt = result["structuredContent"]["results"][0]
        self.assertEqual(receipt["author_ref_key"], self.author)
        self.assertFalse(receipt["posted"])
        self.assertEqual(receipt["sales_vat_source"], "explicit_general_rate")
        self.assertEqual(Decimal(receipt["amounts"]["vat"]), Decimal(22))
        snapshot = OneCDraftRequest.objects.get(kind="document").document_snapshot
        self.assertEqual(snapshot["sales_vat_source"], "explicit_general_rate")
        self.assertFalse(self.call("create_1c_document", self.args).get("isError"))
        self.assertEqual(len(self.fresh.posts), 1)

    def test_new_policy_after_snapshot_blocks_first_post_and_retry(self):
        self.confirm()
        snapshot = writes._document_snapshot
        def changed(*args, **kwargs):
            result = snapshot(*args, **kwargs)
            self.add_conflicting_policy()
            return result
        with patch.object(writes, "_document_snapshot", side_effect=changed):
            result = self.call("create_1c_document", self.args)
            self.assertTrue(result.get("isError"), result)
            self.assertIn("противоречит", result["structuredContent"]["message"])
        retry = self.call("create_1c_document", self.args)
        self.assertTrue(retry.get("isError"), retry)
        self.assertIn("противоречит", retry["structuredContent"]["message"])
        self.assertFalse(self.fresh.posts)

    def test_lost_post_reconciles_original_snapshot_even_after_policy_changed(self):
        self.confirm()
        self.fresh.lose_response = True
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.assertEqual(len(self.fresh.posts), 1)
        self.add_conflicting_policy()
        result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        receipt = result["structuredContent"]["results"][0]
        self.assertEqual(receipt["sales_vat_source"], "explicit_general_rate")
        self.assertEqual(Decimal(receipt["amounts"]["vat"]), Decimal(22))
        self.assertEqual(len(self.fresh.posts), 1)
