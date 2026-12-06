"""Synthetic acquisitions only; these tests never connect to a working 1C base."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree as ET

from django.test import SimpleTestCase, TestCase, override_settings

from pool_service.finance_imports.odata_profit import ODataConfig
from pool_service.services.onec_additional_expenses import RECEIPT, _distribute, verify_expense_sources
from pool_service.services.onec_draft_intent import InvalidIntent, document_intent
from pool_service.services.onec_trade_tax import EXTRA_EXPENSES, require_complete_snapshot
from pool_service.services.onec_write_connection import FreshWriter, WriteError
from pool_service.services.onec_write_documents import document_payload, entity_for
from pool_service.services.onec_write_requests import _same_value
from pool_service.tests.test_onec_writes import (
    BASE, SCHEMA, CAT, LINE, ORDER, ITEMS, UNITS, VAT_RATES, CURRENCY, FreshEndpoint,
    G, S, B, N, xml_schema,
)
from pool_service.tests import test_onec_chat_identity as chat_tests

LOCATION = "Catalog_СтруктурныеЕдиницы"
COST_ROW = EXTRA_EXPENSES + "_Расходы_RowType"
STOCK_ROW = EXTRA_EXPENSES + "_Запасы_RowType"
SOURCE_ROW = RECEIPT + "_Запасы_RowType"
COST = {**LINE, "СтавкаНДС_Key": G, "СуммаНДС": N, "Содержание": S}
STOCK = {**LINE, "СтавкаНДС_Key": G, "СуммаНДС": N, "ДокументПоступления": S,
         "ДокументПоступления_Type": S, "СтруктурнаяЕдиница_Key": G, "Коэффициент": N,
         "СуммаРасходов": N, "СуммаРасходовБезНДС": N,
         "ЗаказПокупателя_Key": G, "Характеристика_Key": G, "Партия_Key": G}
ROWS = {COST_ROW: COST, STOCK_ROW: STOCK, SOURCE_ROW: STOCK}


def expense_schema():
    root = ET.fromstring(xml_schema(ROWS))
    edm = chat_tests.EDM
    for entity in (ORDER, EXTRA_EXPENSES):
        node = root.find(f"{edm}EntityType[@Name='{entity}']")
        name = entity + "Author"
        ET.SubElement(node, edm + "NavigationProperty", Name="Автор", Relationship="StandardODATA." + name,
                      FromRole="Document", ToRole="User")
        link = ET.SubElement(root, edm + "Association", Name=name)
        ET.SubElement(link, edm + "End", Role="Document", Type="StandardODATA." + entity, Multiplicity="*")
        ET.SubElement(link, edm + "End", Role="User", Type="StandardODATA." + chat_tests.USERS, Multiplicity="0..1")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


class ExpenseFixture:
    def install_schema(self):
        header = {key: value for key, value in SCHEMA[ORDER].items() if key != "ВидОперации"}
        self.enterContext(patch.dict(SCHEMA, {
            EXTRA_EXPENSES: {**header, "Автор_Key": G, "ПоложениеСклада": S, "Договор_Key": G,
                            "Запасы": f"Collection(StandardODATA.{STOCK_ROW})",
                            "Расходы": f"Collection(StandardODATA.{COST_ROW})"},
            EXTRA_EXPENSES + "_Запасы": {"Ref_Key": G, **STOCK},
            EXTRA_EXPENSES + "_Расходы": {"Ref_Key": G, **COST},
            RECEIPT: {**SCHEMA[ORDER], "СтруктурнаяЕдиница_Key": G, "Запасы": f"Collection(StandardODATA.{SOURCE_ROW})"},
            LOCATION: CAT,
        }))

    def seed_expenses(self):
        self.enterContext(patch("pool_service.tests.test_onec_writes.xml_schema", side_effect=expense_schema))
        self.location = self.fresh.seed(LOCATION, Description="Синтетический склад")
        self.service = self.fresh.seed(ITEMS, IsFolder=False, Артикул="SYNTH-DELIVERY", Code="SERVICE", ТипНоменклатуры="Услуга")
        self.goods = self.fresh.seed(ITEMS, IsFolder=False, Артикул="SYNTH-STOCK", Code="STOCK")
        self.rate = self.fresh.seed(VAT_RATES, Description="22%", Ставка="22", Расчетная=False, НеОблагается=False, ВидСтавкиНДС="Общая")
        self.source = self.seed_receipt()
        self.args = {"document_type": "ДополнительныеРасходы", "organization": "Организация", "counterparty": "Поставщик",
                     "currency": "RUB", "purchase_receipts": [self.source],
                     "tax": {"price_includes_vat": True, "default_rate": "22", "expected_total": "122", "expected_vat": "22"},
                     "lines": [{"item": "Доставка", "article": "SYNTH-DELIVERY", "quantity": "1", "price": "122"}]}

    def seed_receipt(self):
        return self.fresh.seed(RECEIPT, Number="SYNTH-RECEIPT", Posted=True, Организация_Key=self.fresh.organ,
            ВалютаДокумента_Key=self.fresh.currency, СуммаВключаетНДС=True, СтруктурнаяЕдиница_Key=self.location,
            Запасы=[{"LineNumber": index, "Номенклатура_Key": self.goods, "Количество": "1",
                "ЕдиницаИзмерения": self.fresh.unit, "ЕдиницаИзмерения_Type": "StandardODATA." + UNITS,
                "Цена": str(122 * index), "Сумма": str(122 * index), "Всего": str(122 * index),
                "СуммаНДС": str(22 * index), "СтавкаНДС_Key": self.rate, "СтруктурнаяЕдиница_Key": self.location}
                for index in (1, 2, 3)])

    def compile(self, args=None):
        intent = document_intent(args or self.args)
        return document_payload(self.writer, entity_for(self.writer, intent["document_type"]), intent,
                                str(uuid4()), datetime(2026, 12, 1, tzinfo=timezone.utc))


@override_settings(ONEC_FINANCE_TIME_ZONE="Asia/Barnaul")
class AdditionalExpenseTests(ExpenseFixture, SimpleTestCase):
    def setUp(self):
        self.install_schema()
        self.fresh = FreshEndpoint()
        self.seed_expenses()
        self.enterContext(patch("pool_service.services.onec_write_connection.build_opener", return_value=self.fresh))
        self.writer = FreshWriter(ODataConfig(base_url=BASE, username="test", password="test", timeout_seconds=5,
                                             organization_guids=[self.fresh.organ]))

    def test_delivery_is_separate_from_goods_and_fully_allocated(self):
        body = self.compile()
        self.assertNotIn("ВидОперации", body)
        self.assertFalse(body["Posted"])
        self.assertEqual(body["Расходы"][0]["СуммаНДС"], "22.00")
        self.assertEqual(body["СуммаДокумента"], "122.00")
        self.assertEqual([row["СуммаРасходов"] for row in body["Запасы"]], ["20.33", "40.67", "61.00"])
        self.assertEqual(sum(Decimal(row["СуммаРасходовБезНДС"]) for row in body["Запасы"]), Decimal(100))
        self.assertTrue(all(row["ДокументПоступления"] == self.source for row in body["Запасы"]))
        self.assertEqual([row["Всего"] for row in body["Запасы"]], ["122", "244", "366"])
        require_complete_snapshot(EXTRA_EXPENSES, body)
        verify_expense_sources(self.writer, body)
        self.assertFalse(self.fresh.posts)

    def test_quantity_distribution_and_penny_totals(self):
        self.args["allocation_method"] = "quantity"
        rows = self.compile()["Запасы"]
        self.assertEqual([row["СуммаРасходов"] for row in rows], ["40.67", "40.67", "40.66"])
        for cents in range(1, 15):
            gross = Decimal(cents) / 100
            weights = list(map(Decimal, (1, 2, 17, 100)))
            parts = _distribute(gross, weights)
            taxes = _distribute((gross / 2).quantize(Decimal("0.01")), weights, parts)
            self.assertEqual(sum(parts), gross)
            self.assertTrue(all(tax <= amount for tax, amount in zip(taxes, parts)))

    def test_exclusive_price_mode_and_explicit_exemption(self):
        self.args["tax"] = {"price_includes_vat": False, "default_rate": "22", "expected_total": "148.84", "expected_vat": "26.84"}
        body = self.compile()
        self.assertEqual(body["СуммаДокумента"], "148.84")
        self.assertEqual([row["Сумма"] for row in body["Запасы"]], ["100", "200", "300"])
        verify_expense_sources(self.writer, body)
        self.args["tax"] = {"price_includes_vat": True, "default_rate": "Без НДС"}
        body = self.compile()
        self.assertEqual(body["НалогообложениеНДС"], "НеОблагаетсяНДС")
        self.assertTrue(all(row["СуммаРасходов"] == row["СуммаРасходовБезНДС"] for row in body["Запасы"]))

    def test_multiple_receipts_and_typed_expense_lines(self):
        self.args["purchase_receipts"].append(self.seed_receipt())
        self.args.pop("lines")
        self.args["tables"] = {"Расходы": [{"Номенклатура_Key": self.service, "Количество": "1", "Цена": "122"}]}
        body = self.compile()
        self.assertEqual(len(body["Запасы"]), 6)
        self.assertEqual({row["ДокументПоступления"] for row in body["Запасы"]}, set(self.args["purchase_receipts"]))
        self.assertEqual(sum(Decimal(row["СуммаРасходов"]) for row in body["Запасы"]), Decimal(122))

    def test_missing_deleted_unposted_foreign_and_currency_mismatch_block(self):
        source = self.fresh.objects[RECEIPT][0]
        for field, value in (("DeletionMark", True), ("Posted", False), ("Организация_Key", str(uuid4())),
                             ("ВалютаДокумента_Key", str(uuid4())), ("Запасы", [])):
            old = source[field]
            source[field] = value
            with self.subTest(field=field), self.assertRaises(WriteError):
                self.compile()
            source[field] = old
        self.args["purchase_receipts"] = [str(uuid4())]
        with self.assertRaises(WriteError):
            self.compile()
        self.assertFalse(self.fresh.posts)

    def test_required_tax_receipts_and_service_type_cannot_come_from_comment(self):
        for field in ("purchase_receipts", "currency", "tax"):
            args = deepcopy(self.args)
            args.pop(field)
            args["details"] = "Доставка включает НДС 22%, связать с приобретением"
            with self.subTest(field=field), self.assertRaises(WriteError):
                self.compile(args)
        self.args["lines"][0]["article"] = "SYNTH-STOCK"
        with self.assertRaisesRegex(WriteError, "услугу"):
            self.compile()

    def test_manual_stock_links_and_duplicate_receipts_are_rejected(self):
        args = deepcopy(self.args)
        args["tables"] = {"Запасы": [{"Номенклатура_Key": self.goods, "Количество": "1"}]}
        with self.assertRaises(WriteError):
            self.compile(args)
        for refs in ([self.source, self.source.upper()], [], [self.source] * 11, "not-an-array"):
            with self.subTest(refs=refs), self.assertRaises((InvalidIntent, WriteError)):
                self.compile({**self.args, "purchase_receipts": refs})
        with self.assertRaises(InvalidIntent):
            self.compile({**self.args, "allocation_method": "invented"})
        with self.assertRaises(WriteError):
            self.compile({**self.args, "document_type": ORDER})

    def test_changed_source_and_financial_readback_are_detected(self):
        body = self.compile()
        for field in ("ДокументПоступления", "СуммаРасходов", "СуммаРасходовБезНДС"):
            changed = deepcopy(body["Запасы"])
            changed[0][field] = str(uuid4()) if field == "ДокументПоступления" else "0"
            self.assertFalse(_same_value(self.writer, SCHEMA[EXTRA_EXPENSES]["Запасы"], changed, body["Запасы"]))
        self.fresh.objects[RECEIPT][0]["Запасы"][0]["Количество"] = "2"
        with self.assertRaisesRegex(WriteError, "изменилось"):
            verify_expense_sources(self.writer, body)
        body["Запасы"][0]["СуммаРасходов"] = "0"
        with self.assertRaises(WriteError):
            require_complete_snapshot(EXTRA_EXPENSES, body)

    def test_zero_amount_goods_and_rows_limit(self):
        source = self.fresh.objects[RECEIPT][0]
        for row in source["Запасы"]:
            row.update(Цена="0", Сумма="0", СуммаНДС="0", Всего="0")
        with self.assertRaisesRegex(WriteError, "База распределения"):
            self.compile()
        self.args["allocation_method"] = "quantity"
        self.assertEqual(len(self.compile()["Запасы"]), 3)
        source["Запасы"] = [{**source["Запасы"][0], "LineNumber": index} for index in range(1, 101)]
        with self.assertRaisesRegex(WriteError, "не более 100"):
            self.compile()

    def test_purchase_service_rows_are_not_inventory_allocations(self):
        source = self.fresh.objects[RECEIPT][0]
        source["Запасы"][0]["Номенклатура_Key"] = self.service
        self.assertEqual(len(self.compile()["Запасы"]), 2)


@override_settings(ONEC_MCP_DIRECT_DRAFTS_ENABLED=True, ONEC_MCP_CHAT_IDENTITY_ENABLED=True,
    SITE_URL=chat_tests.SITE, ADVISOR_FINANCE_MCP_AUTH_ISSUER=chat_tests.SITE,
    ONEC_ODATA_BASE_URL=BASE, ONEC_ODATA_USERNAME="reader", ONEC_ODATA_PASSWORD="test-read",
    ONEC_MCP_DRAFT_USERNAME="draft-service", ONEC_MCP_DRAFT_PASSWORD="test-write")
class AdditionalExpenseMcpTests(ExpenseFixture, TestCase):
    # Reuse the authenticated test harness without inheriting its unrelated tests.
    token = chat_tests.ChatIdentityTests.token
    map_user = chat_tests.ChatIdentityTests.map_user
    rpc = chat_tests.ChatIdentityTests.rpc
    call = chat_tests.ChatIdentityTests.call
    confirmation_link = chat_tests.ChatIdentityTests.confirmation_link
    start = chat_tests.ChatIdentityTests.start
    confirm = chat_tests.ChatIdentityTests.confirm

    def setUp(self):
        self.install_schema()
        chat_tests.ChatIdentityTests.setUp(self)
        self.seed_expenses()

    def test_confirmed_author_readback_and_retry(self):
        self.confirm()
        result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        receipt = result["structuredContent"]["results"][0]
        self.assertEqual(receipt["author_ref_key"], self.author)
        self.assertFalse(receipt["posted"])
        self.assertEqual(Decimal(receipt["amounts"]["vat"]), Decimal(22))
        self.assertEqual(receipt["purchase_receipts"], [self.source])
        self.assertEqual(receipt["allocation_verification"], "creation_fields")
        self.assertFalse(self.call("create_1c_document", self.args).get("isError"))
        self.assertEqual(len(self.fresh.posts), 1)

    def test_uncertain_write_reconciles_without_second_post(self):
        self.confirm()
        self.fresh.lose_response = True
        self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(len(self.fresh.posts), 1)
        self.assertEqual(result["structuredContent"]["results"][0]["allocation_verification"], "creation_fields")

    def test_unconfirmed_chat_and_revoked_access_cannot_write(self):
        self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertFalse(self.fresh.posts)
        self.confirm()
        from pool_service.models import OrganizationAccess
        OrganizationAccess.objects.filter(user=self.actor, organization=self.org).delete()
        response = self.rpc("tools/call", {"name": "create_1c_document", "arguments": self.args,
                            "_meta": {"openai/session": "chat-a", "openai/subject": "person-a"}})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.fresh.posts)

    def test_mismatched_written_allocation_blocks_retry(self):
        self.confirm()
        seed = self.fresh.seed
        def altered(entity, **data):
            if entity == EXTRA_EXPENSES:
                data = deepcopy(data)
                data["Запасы"][0]["СуммаРасходов"] = "0"
            return seed(entity, **data)
        with patch.object(self.fresh, "seed", side_effect=altered):
            self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertEqual(len(self.fresh.posts), 1)

    def test_source_change_after_snapshot_stops_first_post(self):
        self.confirm()
        from pool_service.services import onec_write_requests as writes
        snapshot = writes._document_snapshot
        def changed(*args, **kwargs):
            result = snapshot(*args, **kwargs)
            self.fresh.objects[RECEIPT][0]["Posted"] = False
            return result
        with patch.object(writes, "_document_snapshot", side_effect=changed):
            self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_metadata_exposes_receipts_and_allocation_method(self):
        result = self.rpc("tools/list", {}).json()["result"]["tools"]
        tool = next(tool for tool in result if tool["name"] == "create_1c_document")
        self.assertIn("ДополнительныеРасходы", tool["description"])
        fields = tool["inputSchema"]["properties"]
        self.assertEqual(fields["allocation_method"]["enum"], ["amount", "quantity"])
        self.assertEqual(fields["purchase_receipts"]["maxItems"], 10)
