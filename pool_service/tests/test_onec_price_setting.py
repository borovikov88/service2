"""Synthetic price drafts only; no test writes to a real 1C database."""
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree as ET

from django.test import SimpleTestCase, TestCase, override_settings

from pool_service.finance_imports.odata_profit import ODataConfig
from pool_service.services.onec_draft_intent import InvalidIntent, document_intent
from pool_service.services.onec_price_setting import PRICE_SETTING, PRICE_TYPES, RECEIPT, verify_price_source
from pool_service.services.onec_write_connection import FreshWriter, WriteError
from pool_service.services.onec_write_documents import document_payload, entity_for
from pool_service.tests.test_onec_writes import BASE, SCHEMA, CAT, DOC, LINE, ORDER, ITEMS, UNITS, CURRENCY, FreshEndpoint, G, S, B, N, xml_schema
from pool_service.tests import test_onec_chat_identity as chat_tests

PRICE_ROW = PRICE_SETTING + "_Запасы_RowType"
SOURCE_ROW = RECEIPT + "_Запасы_RowType"
CHARACTERISTICS = "Catalog_ХарактеристикиНоменклатуры"
PRICE_COLUMNS = {"LineNumber": "Edm.Int64", "Номенклатура_Key": G, "Характеристика_Key": G,
                 "ВидЦены_Key": G, "Валюта_Key": G, "Цена": N, "ЕдиницаИзмерения": S,
                 "ЕдиницаИзмерения_Type": S, "ЕдиницаИзмеренияЦены": S, "ЕдиницаИзмеренияЦены_Type": S}
SOURCE_COLUMNS = {**LINE, "Характеристика_Key": G, "СуммаНДС": N}


def price_schema():
    root = ET.fromstring(xml_schema({PRICE_ROW: PRICE_COLUMNS, SOURCE_ROW: SOURCE_COLUMNS}))
    edm = chat_tests.EDM
    for entity in (ORDER, PRICE_SETTING):
        node = root.find(f"{edm}EntityType[@Name='{entity}']")
        name = entity + "Author"
        ET.SubElement(node, edm + "NavigationProperty", Name="Автор", Relationship="StandardODATA." + name,
                      FromRole="Document", ToRole="User")
        link = ET.SubElement(root, edm + "Association", Name=name)
        ET.SubElement(link, edm + "End", Role="Document", Type="StandardODATA." + entity, Multiplicity="*")
        ET.SubElement(link, edm + "End", Role="User", Type="StandardODATA." + chat_tests.USERS, Multiplicity="0..1")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


class PriceFixture:
    def configured_ruble_scope(self, **overrides):
        values = {"ONEC_ODATA_BASE_URL": BASE, "ONEC_ODATA_USERNAME": "test", "ONEC_ODATA_PASSWORD": "test",
                  "ONEC_ODATA_ORGANIZATION_GUIDS": [self.fresh.organ],
                  "ONEC_ODATA_PAYROLL_CURRENCY_CODE": "RUB", "ONEC_ODATA_PAYROLL_CURRENCY_GUID": self.fresh.currency,
                  "ONEC_ODATA_PAYROLL_AUTO_COVERAGE_GUIDS": self.fresh.organ}
        return override_settings(**{**values, **overrides})

    def install_schema(self):
        self.enterContext(patch.dict(SCHEMA, {
            PRICE_SETTING: {**{k: v for k, v in DOC.items() if k != "Организация_Key"}, "Автор_Key": G,
                            "ДокументОснование": S, "ДокументОснование_Type": S, "Запасы": f"Collection(StandardODATA.{PRICE_ROW})"},
            RECEIPT: {**SCHEMA[ORDER], "Запасы": f"Collection(StandardODATA.{SOURCE_ROW})"},
            PRICE_TYPES: {**CAT, "ТипВидаЦен": S, "ВалютаЦены_Key": G, "ЦенаВключаетНДС": B,
                          "Недействителен": B, "РассчитыватьАвтоматически": B, "НесколькоВалютДляЦен": B},
            CHARACTERISTICS: CAT,
        }))

    def seed_prices(self):
        self.enterContext(patch("pool_service.tests.test_onec_writes.xml_schema", side_effect=price_schema))
        self.kind = self.fresh.seed(PRICE_TYPES, Description="Синтетическая цена", ТипВидаЦен="Статический",
            ВалютаЦены_Key=self.fresh.currency, ЦенаВключаетНДС=True, Недействителен=False,
            РассчитыватьАвтоматически=False, НесколькоВалютДляЦен=False)
        self.goods = [self.fresh.seed(ITEMS, IsFolder=False, Description=f"Синтетический товар {i}") for i in (1, 2)]
        self.source = self.fresh.seed(RECEIPT, Number="SYNTH-RECEIPT", Date="2001-01-01T10:00:00", Posted=True,
            Организация_Key=self.fresh.organ, ВалютаДокумента_Key=self.fresh.currency, СуммаВключаетНДС=True,
            Запасы=[{"LineNumber": i, "Номенклатура_Key": item, "Количество": qty,
                     "Цена": price, "Сумма": gross, "Всего": gross, "СуммаНДС": vat,
                     "ЕдиницаИзмерения": self.fresh.unit, "ЕдиницаИзмерения_Type": "StandardODATA." + UNITS}
                    for i, item, qty, price, gross, vat in [(1, self.goods[0], "2", "122", "244", "44"),
                                                          (2, self.goods[1], "3", "12", "36", "6")]])
        self.args = {"document_type": "УстановкаЦенНоменклатуры", "price_setting": {
            "purchase_receipt": self.source, "price_type": "Синтетическая цена", "method": "receipt"}}

    def compile(self, args=None):
        intent = document_intent(self.args if args is None else args)
        return document_payload(self.writer, entity_for(self.writer, intent["document_type"]), intent,
                                str(uuid4()), datetime(2026, 12, 1, tzinfo=timezone.utc))


@override_settings(ONEC_FINANCE_TIME_ZONE="Asia/Barnaul")
class PriceSettingTests(PriceFixture, SimpleTestCase):
    def setUp(self):
        self.install_schema()
        self.fresh = FreshEndpoint()
        self.seed_prices()
        self.enterContext(patch("pool_service.services.onec_write_connection.build_opener", return_value=self.fresh))
        self.writer = FreshWriter(ODataConfig(base_url=BASE, username="test", password="test", timeout_seconds=5,
                                             organization_guids=[self.fresh.organ]))

    def test_native_basis_goods_price_kind_currency_and_units(self):
        body = self.compile()
        self.assertFalse(body["Posted"])
        self.assertNotIn("Организация_Key", body)
        self.assertEqual(body["ДокументОснование"], self.source)
        self.assertEqual(body["ДокументОснование_Type"], "StandardODATA." + RECEIPT)
        self.assertEqual([row["Цена"] for row in body["Запасы"]], ["122.00", "12.00"])
        for row in body["Запасы"]:
            self.assertEqual(row["ВидЦены_Key"], self.kind)
            self.assertEqual(row["Валюта_Key"], self.fresh.currency)
            self.assertEqual(row["ЕдиницаИзмеренияЦены"], self.fresh.unit)
        verify_price_source(self.writer, body, document_intent(self.args), self.writer.price_source_digest)
        self.assertFalse(self.fresh.posts)

    def test_tax_inclusion_and_discounted_cost_are_taken_from_source(self):
        self.fresh.objects[PRICE_TYPES][0]["ЦенаВключаетНДС"] = False
        self.assertEqual([r["Цена"] for r in self.compile()["Запасы"]], ["100.00", "10.00"])
        source = self.fresh.objects[RECEIPT][0]
        source["СуммаВключаетНДС"] = False
        for row in source["Запасы"]:
            row["Сумма"] = str(int(row["Всего"]) - int(row["СуммаНДС"]))
            row["Цена"] = "999"  # Before discounts; the actual settled cost governs this mode.
        self.assertEqual([r["Цена"] for r in self.compile()["Запасы"]], ["100.00", "10.00"])

    def test_markup_rounding_and_explicit_prices(self):
        spec = self.args["price_setting"]
        spec.update(method="markup", markup_percent="12.5")
        self.assertEqual([r["Цена"] for r in self.compile()["Запасы"]], ["137.25", "13.50"])
        spec.pop("markup_percent")
        spec.update(method="explicit", prices=[{"source_line": 1, "price": "150.12"}, {"source_line": 2, "price": "0"}])
        self.assertEqual([r["Цена"] for r in self.compile()["Запасы"]], ["150.12", "0"])

    def test_price_kind_by_ref_and_explicit_organization_match(self):
        self.args["price_setting"]["price_type"] = self.kind
        self.args["organization"] = "Организация"
        self.compile()
        self.args["organization"] = "Другая организация"
        with self.assertRaises(WriteError):
            self.compile()

    def test_duplicate_goods_merge_only_when_prices_equal(self):
        source = self.fresh.objects[RECEIPT][0]
        source["Запасы"].append({**source["Запасы"][0], "LineNumber": 3})
        self.assertEqual(len(self.compile()["Запасы"]), 2)
        source["Запасы"][2].update(Всего="488", Сумма="488", СуммаНДС="88")
        with self.assertRaisesRegex(WriteError, "разные новые цены"):
            self.compile()
        spec = self.args["price_setting"]
        spec.update(method="explicit", prices=[{"source_line": i, "price": "100"} for i in (1, 2, 3)])
        self.assertEqual(len(self.compile()["Запасы"]), 2)

    def test_characteristics_stay_distinct_and_services_are_skipped(self):
        characteristic = self.fresh.seed(CHARACTERISTICS, Description="Синтетическая характеристика")
        source = self.fresh.objects[RECEIPT][0]
        source["Запасы"].append({**source["Запасы"][0], "LineNumber": 3, "Характеристика_Key": characteristic})
        service = self.fresh.seed(ITEMS, IsFolder=False, ТипНоменклатуры="Услуга")
        source["Запасы"].append({"LineNumber": 4, "Номенклатура_Key": service})
        body = self.compile()
        self.assertEqual(len(body["Запасы"]), 3)
        self.assertEqual(body["Запасы"][2]["Характеристика_Key"], characteristic)

    def test_source_scope_status_currency_and_date_gate(self):
        source = self.fresh.objects[RECEIPT][0]
        for key, value in (("DeletionMark", True), ("Posted", False), ("Организация_Key", str(uuid4())),
                           ("ВалютаДокумента_Key", str(uuid4())), ("Date", "2099-01-01T00:00:00"), ("Запасы", [])):
            old = source[key]
            with self.subTest(key=key):
                source[key] = value
                with self.assertRaises(WriteError):
                    self.compile()
            source[key] = old
        with self.assertRaises(WriteError):
            self.compile({**self.args, "fields": {"Date": "2000-01-01T00:00:00"}})
        self.assertFalse(self.fresh.posts)

    def test_automatic_formula_inactive_or_foreign_currency_price_kind_blocks(self):
        kind = self.fresh.objects[PRICE_TYPES][0]
        for key, value in (("Недействителен", True), ("DeletionMark", True), ("ТипВидаЦен", "ДинамическийФормула"),
                           ("РассчитыватьАвтоматически", True), ("НесколькоВалютДляЦен", True),
                           ("ВалютаЦены_Key", str(uuid4())), ("ЦенаВключаетНДС", None)):
            old = kind[key]
            with self.subTest(key=key):
                kind[key] = value
                with self.assertRaises(WriteError):
                    self.compile()
            kind[key] = old

    def test_incomplete_or_inconsistent_source_rows_block(self):
        row = self.fresh.objects[RECEIPT][0]["Запасы"][0]
        for key, value in (("Количество", "0"), ("СуммаНДС", "999"), ("Сумма", "10"),
                           ("ЕдиницаИзмерения", str(uuid4())), ("LineNumber", "2"), ("Всего", "NaN")):
            old = row[key]
            with self.subTest(key=key):
                row[key] = value
                with self.assertRaises(WriteError):
                    self.compile()
            row[key] = old

    def test_unpublished_currency_uses_only_existing_exact_source_binding(self):
        self.writer.entities.pop(CURRENCY)
        with self.configured_ruble_scope():
            self.assertEqual(self.compile()["Запасы"][0]["Валюта_Key"], self.fresh.currency)
        for overrides in ({"ONEC_ODATA_BASE_URL": BASE.replace("example", "other-example")},
                          {"ONEC_ODATA_ORGANIZATION_GUIDS": [self.fresh.organ, str(uuid4())]},
                          {"ONEC_ODATA_PAYROLL_AUTO_COVERAGE_GUIDS": ""},
                          {"ONEC_ODATA_PAYROLL_CURRENCY_CODE": "USD"},
                          {"ONEC_ODATA_PAYROLL_CURRENCY_GUID": str(uuid4())}):
            with self.subTest(overrides=overrides), self.configured_ruble_scope(**overrides), self.assertRaises(WriteError):
                self.compile()

    def test_published_currency_rechecked_without_configuration_fallback(self):
        body = self.compile()
        self.fresh.objects[CURRENCY][0]["DeletionMark"] = True
        with self.configured_ruble_scope(), patch("pool_service.services.onec_price_setting._currency_codes") as binding:
            with self.assertRaises(WriteError):
                verify_price_source(self.writer, body, document_intent(self.args), self.writer.price_source_digest)
            binding.assert_not_called()

    def test_no_manual_tables_or_header_basis_injection(self):
        for extra in ({"lines": [{"item": "Любой", "quantity": "1"}]},
                      {"tables": {"Запасы": [{"Номенклатура_Key": self.goods[0], "Цена": "1"}]}},
                      {"fields": {"ДокументОснование": str(uuid4())}}, {"currency": "RUB"},
                      {"tax": {"price_includes_vat": True}}, {"counterparty": "Поставщик"},
                      {"purchase_receipts": [self.source]}):
            with self.subTest(extra=extra), self.assertRaises(WriteError):
                self.compile({**self.args, **extra})
        with self.assertRaises(WriteError):
            self.compile({**self.args, "document_type": ORDER})
        with self.assertRaises(WriteError):
            self.compile({"document_type": PRICE_SETTING, "details": "Цены по поступлению"})

    def test_invalid_price_rules_and_missing_or_extra_explicit_lines(self):
        original = self.args["price_setting"]
        for extra in ({"method": "other"}, {"method": "markup"}, {"markup_percent": "5"},
                      {"method": "markup", "markup_percent": "-1"}, {"method": "markup", "markup_percent": "10001"},
                      {"method": "explicit", "prices": []},
                      {"method": "explicit", "prices": [{"source_line": 1, "price": "1.001"}]},
                      {"method": "explicit", "prices": [{"source_line": True, "price": "1"}]},
                      {"method": "explicit", "prices": [{"source_line": 1, "price": "1"}] * 2}):
            with self.subTest(extra=extra), self.assertRaises((InvalidIntent, WriteError)):
                self.compile({**self.args, "price_setting": {**original, **extra}})
        for positions in ((1,), (1, 2, 3)):
            with self.assertRaises(WriteError):
                self.compile({**self.args, "price_setting": {**original, "method": "explicit", "prices": [
                    {"source_line": i, "price": "1"} for i in positions]}})


@override_settings(ONEC_MCP_DIRECT_DRAFTS_ENABLED=True, ONEC_MCP_CHAT_IDENTITY_ENABLED=True,
    SITE_URL=chat_tests.SITE, ADVISOR_FINANCE_MCP_AUTH_ISSUER=chat_tests.SITE,
    ONEC_ODATA_BASE_URL=BASE, ONEC_ODATA_USERNAME="reader", ONEC_ODATA_PASSWORD="test-read",
    ONEC_MCP_DRAFT_USERNAME="draft-service", ONEC_MCP_DRAFT_PASSWORD="test-write")
class PriceSettingMcpTests(PriceFixture, TestCase):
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
        self.seed_prices()

    def test_confirmed_author_price_receipt_and_idempotent_retry(self):
        self.confirm()
        result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        receipt = result["structuredContent"]["results"][0]
        self.assertEqual(receipt["author_ref_key"], self.author)
        self.assertTrue(receipt["initial_author_matches"])
        self.assertFalse(receipt["posted"])
        self.assertEqual(receipt["purchase_receipt"], self.source)
        self.assertEqual(receipt["price_verification"], "creation_fields")
        self.assertEqual([r["price"] for r in receipt["prices"]], ["122.00", "12.00"])
        self.assertFalse(self.call("create_1c_document", self.args).get("isError"))
        self.assertEqual(len(self.fresh.posts), 1)

    def test_lost_response_reconciles_original_prices_even_after_source_change(self):
        self.confirm()
        self.fresh.lose_response = True
        self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.fresh.objects[RECEIPT][0]["Запасы"][0]["Всего"] = "999"
        result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(result["structuredContent"]["results"][0]["prices"][0]["price"], "122.00")
        self.assertEqual(len(self.fresh.posts), 1)

    def test_source_change_with_unchanged_unit_price_blocks_first_write(self):
        self.confirm()
        from pool_service.services import onec_write_requests as writes
        snapshot = writes._document_snapshot
        def changed(*args, **kwargs):
            result = snapshot(*args, **kwargs)
            self.fresh.objects[RECEIPT][0]["Запасы"][0].update(Количество="4", Всего="488", Сумма="488", СуммаНДС="88")
            return result
        with patch.object(writes, "_document_snapshot", side_effect=changed):
            self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_price_type_change_blocks_first_write(self):
        self.confirm()
        from pool_service.services import onec_write_requests as writes
        snapshot = writes._document_snapshot
        def changed(*args, **kwargs):
            result = snapshot(*args, **kwargs)
            self.fresh.objects[PRICE_TYPES][0]["ЦенаВключаетНДС"] = False
            return result
        with patch.object(writes, "_document_snapshot", side_effect=changed):
            self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertFalse(self.fresh.posts)

    def test_mismatched_written_prices_block_retry(self):
        self.confirm()
        seed = self.fresh.seed
        def altered(entity, **data):
            if entity == PRICE_SETTING:
                data = deepcopy(data)
                data["Запасы"][0]["Цена"] = "1"
            return seed(entity, **data)
        with patch.object(self.fresh, "seed", side_effect=altered):
            self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertEqual(len(self.fresh.posts), 1)

    def test_unconfirmed_revoked_and_changed_source_scope_block(self):
        self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertFalse(self.fresh.posts)
        self.confirm()
        self.assertFalse(self.call("create_1c_document", self.args).get("isError"))
        self.fresh.objects[RECEIPT][0]["Организация_Key"] = str(uuid4())
        self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertEqual(len(self.fresh.posts), 1)
        from pool_service.models import OrganizationAccess
        OrganizationAccess.objects.filter(user=self.actor, organization=self.org).delete()
        response = self.rpc("tools/call", {"name": "create_1c_document", "arguments": self.args,
            "_meta": {"openai/session": "chat-a", "openai/subject": "person-a"}})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(len(self.fresh.posts), 1)

    def test_tool_schema_exposes_price_setting_modes(self):
        result = self.rpc("tools/list", {}).json()["result"]["tools"]
        tool = next(t for t in result if t["name"] == "create_1c_document")
        self.assertIn("УстановкаЦенНоменклатуры", tool["description"])
        spec = tool["inputSchema"]["properties"]["price_setting"]
        self.assertEqual(spec["required"], ["purchase_receipt", "price_type", "method"])
        self.assertEqual(spec["properties"]["method"]["enum"], ["receipt", "markup", "explicit"])

    def test_mcp_without_currency_collection_uses_existing_ruble_binding(self):
        self.confirm()
        schema = {key: value for key, value in SCHEMA.items() if key != CURRENCY}
        with patch.dict(SCHEMA, schema, clear=True), self.configured_ruble_scope():
            result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(result["structuredContent"]["results"][0]["prices"][0]["currency_ref"], self.fresh.currency)
        self.assertEqual(len(self.fresh.posts), 1)

    def test_unattempted_old_snapshot_cannot_skip_source_validation(self):
        self.confirm()
        from pool_service.services import onec_write_requests as writes
        snapshot = writes._document_snapshot
        def old(*args, **kwargs):
            result = snapshot(*args, **kwargs)
            args[0].document_snapshot.pop("price_version")
            return result
        with patch.object(writes, "_document_snapshot", side_effect=old):
            self.assertTrue(self.call("create_1c_document", self.args)["isError"])
        self.assertFalse(self.fresh.posts)
