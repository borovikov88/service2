"""Financial boundary tests with synthetic metadata; never writes live 1C."""
from copy import deepcopy
import json
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree as ET

from django.test import SimpleTestCase, override_settings

from pool_service.services.onec_draft_intent import document_intent, nomenclature_intent, InvalidIntent
from pool_service.services.onec_write_connection import AccessDenied, FreshWriter, TransportFailure, WriteError
from pool_service.services.onec_trade_currency import resolve_currency
from pool_service.services.onec_write_documents import document_payload, entity_for
from pool_service.services.onec_write_requests import _item_payload, _same_value
from pool_service.services.onec_trade_tax import TRADE, SALES, POLICY, require_complete_snapshot, seller_policy
from pool_service.tests.test_onec_writes import (
    FreshEndpoint, xml_schema, SCHEMA, LINE, ORDER, ITEMS, UNITS, VAT_RATES, CAT, G, S, B, D, N, ORG, SUPPLIER, CURRENCY, BASE,
)
from pool_service.finance_imports.odata_profit import ODataConfig

CUSTOMER_ORDER = "Document_ЗаказПокупателя"
CUSTOMER_STOCK_ROW = CUSTOMER_ORDER + "_Запасы_RowType"
CUSTOMER_STOCK = {name: kind for name, kind in LINE.items() if name != "Номенклатура_Key"}
CUSTOMER_STOCK.update({"Номенклатура": S, "Номенклатура_Type": S, "СтавкаНДС_Key": G,
                       "СуммаНДС": N, "ТипНоменклатурыЗапас": B})


@override_settings(ONEC_FINANCE_TIME_ZONE="Asia/Barnaul")
class TradeTaxTests(SimpleTestCase):
    def setUp(self):
        additions = {POLICY: {"Period": D, "Организация_Key": G, "ПрименяетсяОсвобождениеОтУплатыНДС": B, "СтавкаНалогообложенияПриУСН": S},
                     "Catalog_ДоговорыКонтрагентов": {**CAT, "Owner": S, "Owner_Type": S, "Организация_Key": G, "ВалютаРасчетов_Key": G, "Недействителен": B,
                         "ВидДоговора": S, "ДатаДоговора": D, "СрокДействия": D},
                     "Catalog_СтруктурныеЕдиницы": CAT}
        for entity in TRADE:
            additions[entity] = {**SCHEMA[ORDER], "СтруктурнаяЕдиница_Key": G, "ПоложениеСклада": S, "Договор_Key": G,
                                 "Расходы": SCHEMA[ORDER]["Запасы"]}
        # UNF publishes the customer order's item as a compound reference.
        additions[CUSTOMER_ORDER]["Запасы"] = f"Collection(StandardODATA.{CUSTOMER_STOCK_ROW})"
        additions[CUSTOMER_ORDER + "_Запасы"] = {"Ref_Key": G, **CUSTOMER_STOCK}
        self.enterContext(patch.dict(SCHEMA, additions))
        self.enterContext(patch("pool_service.tests.test_onec_writes.xml_schema",
                                side_effect=lambda: xml_schema({CUSTOMER_STOCK_ROW: CUSTOMER_STOCK})))
        self.fresh = FreshEndpoint()
        self.fresh.enable_retail_prices()
        self.item = self.fresh.seed(ITEMS, Артикул="SYNTH-01", Code="01", IsFolder=False)
        self.stock = self.fresh.seed("Catalog_СтруктурныеЕдиницы", Description="Тестовый склад")
        self.rates = {}
        for rate in (0, 5, 7, 10, 20, 22):
            self.rates[rate] = self.fresh.seed(VAT_RATES, Description=str(rate)+"%", Ставка=str(rate), Расчетная=False,
                НеОблагается=False, ВидСтавкиНДС="Общая" if rate in (20, 22) else "Пониженная")
        self.config = ODataConfig(base_url=BASE, username="test", password="test", timeout_seconds=5, organization_guids=[self.fresh.organ])
        self.enterContext(patch("pool_service.services.onec_write_connection.build_opener", return_value=self.fresh))
        self.writer = FreshWriter(self.config)
        self.policy = {"Period": "2026-01-01T00:00:00", "Организация_Key": self.fresh.organ,
                       "ПрименяетсяОсвобождениеОтУплатыНДС": False, "СтавкаНалогообложенияПриУСН": "ПониженнаяУСН"}
        self.enterContext(patch.object(self.writer, "latest", return_value=self.policy))
        self.args = {"document_type": ORDER, "organization": "Организация", "counterparty": "Поставщик", "currency": "RUB",
                     "tax": {"price_includes_vat": True, "default_rate": "22"},
                     "lines": [{"item": "Тест", "article": "SYNTH-01", "quantity": "2", "price": "61"}]}

    def compile(self, args=None):
        intent = document_intent(args or self.args)
        # VAT matrix deliberately exercises both supported price-type modes.
        self.fresh.objects["Catalog_ВидыЦен"][0]["ЦенаВключаетНДС"] = intent.get("tax", {}).get("price_includes_vat", True)
        return document_payload(self.writer, entity_for(self.writer, intent["document_type"]), intent, str(uuid4()), datetime(2026, 12, 1, tzinfo=timezone.utc))

    def test_four_documents_two_price_modes_and_different_seller_tax(self):
        for entity in sorted(TRADE):
            for inclusive in (True, False):
                args = deepcopy(self.args)
                args["document_type"] = entity
                args["tax"] = {"price_includes_vat": inclusive}
                if entity not in SALES:
                    args["tax"]["default_rate"] = "22"
                args["fields"] = {"СтруктурнаяЕдиница_Key": self.stock}
                with self.subTest(entity=entity, inclusive=inclusive):
                    body = self.compile(args)
                    rate = 5 if entity in SALES else 22
                    row = body["Запасы"][0]
                    self.assertEqual(row["СтавкаНДС_Key"], self.rates[rate])
                    vat = (Decimal(122) * rate / (100+rate if inclusive else 100)).quantize(Decimal("0.01"))
                    self.assertEqual(Decimal(row["СуммаНДС"]), vat)
                    self.assertEqual(Decimal(body["СуммаДокумента"]), 122 if inclusive else 122+vat)
                    self.assertFalse(body["Posted"])
                    self.assertFalse(self.fresh.posts)

    def test_typed_tables_use_same_calculation_and_require_price_mode(self):
        args = deepcopy(self.args)
        args.pop("lines")
        args["tables"] = {"Запасы": [{"Номенклатура_Key": self.item, "Количество": "2", "Цена": "61", "СтавкаНДС_Key": self.rates[22]}]}
        self.assertEqual(self.compile(args)["Запасы"][0]["СуммаНДС"], "22.00")
        args.pop("tax")
        with self.assertRaisesRegex(WriteError, "включён"):
            self.compile(args)
        args["fields"] = {"СуммаВключаетНДС": False}
        self.assertEqual(self.compile(args)["Запасы"][0]["СуммаНДС"], "26.84")

    def test_customer_order_compound_item_matches_in_lines_tables_and_readback(self):
        args = deepcopy(self.args)
        args["document_type"] = CUSTOMER_ORDER
        args["tax"] = {"price_includes_vat": True, "expected_total": "122", "expected_vat": "5.81"}
        friendly = self.compile(args)
        row = friendly["Запасы"][0]
        self.assertNotIn("Номенклатура_Key", row)
        self.assertEqual((row["Номенклатура"], row["Номенклатура_Type"]),
                         (self.item, "StandardODATA." + ITEMS))
        self.assertTrue(row["ТипНоменклатурыЗапас"])
        args.pop("lines")
        args["tables"] = {"Запасы": [{"Номенклатура": self.item, "Номенклатура_Type": "StandardODATA." + ITEMS,
                                     "Количество": "2", "Цена": "61"}]}
        typed = self.compile(args)
        self.assertEqual(typed["Запасы"], friendly["Запасы"])
        require_complete_snapshot(CUSTOMER_ORDER, typed)
        actual = deepcopy(typed["Запасы"])
        declared = SCHEMA[CUSTOMER_ORDER]["Запасы"]
        self.assertTrue(_same_value(self.writer, declared, actual, typed["Запасы"]))
        for field, value in (("Номенклатура", str(uuid4())), ("Номенклатура_Type", "StandardODATA." + SUPPLIER),
                             ("СуммаНДС", "0")):
            changed = deepcopy(actual)
            changed[0][field] = value
            self.assertFalse(_same_value(self.writer, declared, changed, typed["Запасы"]))
        self.assertFalse(self.fresh.posts)

    def test_customer_order_rejects_missing_wrong_deleted_or_foreign_item(self):
        args = deepcopy(self.args)
        args["document_type"] = CUSTOMER_ORDER
        args["tax"].pop("default_rate")
        args.pop("lines")
        deleted = self.fresh.seed(ITEMS, IsFolder=False, DeletionMark=True)
        valid = {"Номенклатура": self.item, "Номенклатура_Type": "StandardODATA." + ITEMS}
        invalid = [{}, {"Номенклатура": self.item}, {"Номенклатура_Type": "StandardODATA." + ITEMS},
                   {**valid, "Номенклатура_Type": "StandardODATA." + SUPPLIER},
                   *({**valid, "Номенклатура": key} for key in (str(uuid4()), deleted, self.fresh.supplier))]
        for item in invalid:
            args["tables"] = {"Запасы": [{"Количество": "2", "Цена": "61", **item}]}
            with self.subTest(item=item), self.assertRaises(WriteError):
                self.compile(args)
        self.assertFalse(self.fresh.posts)

    def test_comment_does_not_supply_vat_or_price_mode(self):
        for missing in ("default_rate", "price_includes_vat"):
            args = deepcopy(self.args)
            args["tax"].pop(missing)
            args["details"] = "Цена включает НДС 22%, налог 22 руб."
            with self.subTest(missing=missing), self.assertRaises(WriteError):
                self.compile(args)
        self.assertFalse(self.fresh.posts)

    def test_mixed_rates_zero_and_exemption_are_distinct(self):
        self.args["lines"] = [{"item": "Тест", "article": "SYNTH-01", "quantity": "1", "price": "100", "vat_rate": rate}
                              for rate in ("22", "10", "0", "Без НДС")]
        rows = self.compile()["Запасы"]
        self.assertEqual([row["СуммаНДС"] for row in rows], ["18.03", "9.09", "0.00", "0.00"])
        self.assertNotEqual(rows[2]["СтавкаНДС_Key"], rows[3]["СтавкаНДС_Key"])

    def test_supplier_rounding_preserved_and_totals_checked(self):
        self.args["lines"][0]["vat_amount"] = "21.99"
        self.args["tax"].update(expected_total="122", expected_vat="21.99")
        self.assertEqual(self.compile()["Запасы"][0]["СуммаНДС"], "21.99")
        self.args["tax"]["expected_vat"] = "22"
        with self.assertRaisesRegex(WriteError, "Итоги"):
            self.compile()
        self.args["lines"][0]["vat_amount"] = "0"
        with self.assertRaisesRegex(WriteError, "СуммаНДС"):
            self.compile()

    def test_sales_rejects_supplier_rate_and_uses_effective_org_policy(self):
        self.args["document_type"] = "Document_ЗаказПокупателя"
        with self.assertRaisesRegex(WriteError, "противоречит"):
            self.compile()
        self.args["tax"].pop("default_rate")
        self.assertEqual(self.compile()["Запасы"][0]["СтавкаНДС_Key"], self.rates[5])
        self.writer.latest.assert_called_with(POLICY, ["Period", "Организация_Key", "ПрименяетсяОсвобождениеОтУплатыНДС", "СтавкаНалогообложенияПриУСН"],
            "Организация_Key eq guid'"+self.fresh.organ+"'", "2026-12-01T07:00:00")
        self.policy["СтавкаНалогообложенияПриУСН"] = "ОбщаяУСН"
        self.assertEqual(self.compile()["Запасы"][0]["СтавкаНДС_Key"], self.rates[7])
        self.policy["ПрименяетсяОсвобождениеОтУплатыНДС"] = True
        self.assertEqual(self.compile()["Запасы"][0]["СтавкаНДС_Key"], self.fresh.no_vat)

    def test_sales_uses_document_date_and_product_reduced_category(self):
        self.args["document_type"] = "Document_ЗаказПокупателя"
        self.args["tax"].pop("default_rate")
        self.policy["СтавкаНалогообложенияПриУСН"] = "Общая"
        self.args["source_date"] = "2026-01-01"
        self.args["fields"] = {"Date": "2025-12-31T12:00:00"}
        self.assertEqual(self.compile()["Запасы"][0]["СтавкаНДС_Key"], self.rates[20])
        self.args["fields"]["Date"] = "2026-01-01T00:00:00"
        self.assertEqual(self.compile()["Запасы"][0]["СтавкаНДС_Key"], self.rates[22])
        self.fresh.objects[ITEMS][0]["ВидСтавкиНДС"] = "Пониженная"
        self.assertEqual(self.compile()["Запасы"][0]["СтавкаНДС_Key"], self.rates[10])

    def test_missing_policy_or_unknown_product_category_blocks_sale(self):
        self.args["document_type"] = "Document_ЗаказПокупателя"
        self.args["tax"].pop("default_rate")
        self.writer.latest.return_value = None
        with self.assertRaisesRegex(WriteError, "Нет настроек"):
            self.compile()
        self.writer.latest.return_value = self.policy
        self.fresh.objects[ITEMS][0]["ВидСтавкиНДС"] = ""
        with self.assertRaisesRegex(WriteError, "вид ставки"):
            self.compile()

    def test_explicit_general_sales_rate_fills_only_empty_policy_and_preserves_categories(self):
        self.args["document_type"] = CUSTOMER_ORDER
        self.writer.latest.return_value = None
        for inclusive, total, vat in ((True, "122.00", "22.00"), (False, "148.84", "26.84")):
            self.args["tax"]["price_includes_vat"] = inclusive
            body = self.compile()
            self.assertEqual(body["СуммаДокумента"], total)
            self.assertEqual(body["Запасы"][0]["СуммаНДС"], vat)
            self.assertEqual(self.writer.sales_vat_source, "explicit_general_rate")
        self.fresh.objects[ITEMS][0]["ВидСтавкиНДС"] = "Пониженная"
        with self.assertRaisesRegex(WriteError, "противоречит"):
            self.compile()
        self.args["lines"][0]["vat_rate"] = "10"
        self.assertEqual(self.compile()["Запасы"][0]["СтавкаНДС_Key"], self.rates[10])
        self.assertFalse(self.fresh.posts)

    def test_explicit_sales_rate_cannot_infer_policy_from_line_or_comment(self):
        self.args["document_type"] = CUSTOMER_ORDER
        self.writer.latest.return_value = None
        self.args["tax"].pop("default_rate")
        self.args["lines"][0]["vat_rate"] = "22"
        self.args["details"] = "Сотрудник подтвердил НДС 22%"
        with self.assertRaisesRegex(WriteError, "Нет настроек"):
            self.compile()
        for hint in ("0", "5", "7", "10", "20", "23"):
            self.args["tax"]["default_rate"] = hint
            with self.subTest(hint=hint), self.assertRaises(WriteError):
                self.compile()
        self.assertFalse(self.fresh.posts)

    def test_explicit_no_vat_needs_structured_confirmation_and_real_no_vat_rate(self):
        self.args["document_type"] = CUSTOMER_ORDER
        self.writer.latest.return_value = None
        self.args["tax"].pop("default_rate")
        self.args["lines"][0]["vat_rate"] = "Без НДС"
        self.args["details"] = "Продажа без НДС"
        with self.assertRaisesRegex(WriteError, "Нет настроек"):
            self.compile()
        self.args["tax"]["default_rate"] = "Без НДС"
        for inclusive in (True, False):
            self.args["tax"]["price_includes_vat"] = inclusive
            body = self.compile()
            self.assertEqual(self.writer.sales_vat_source, "explicit_no_vat")
            self.assertEqual(body["НалогообложениеНДС"], "НеОблагаетсяНДС")
            self.assertEqual(body["СуммаДокумента"], "122.00")
            self.assertEqual(body["Запасы"][0]["СуммаНДС"], "0.00")
            self.assertEqual(body["Запасы"][0]["СтавкаНДС_Key"], self.fresh.no_vat)
            self.assertNotEqual(body["Запасы"][0]["СтавкаНДС_Key"], self.rates[0])
        self.writer.latest.return_value = self.policy
        with self.assertRaisesRegex(WriteError, "противоречит"):
            self.compile()
        self.writer.latest.side_effect = AccessDenied("denied")
        with self.assertRaises(AccessDenied):
            self.compile()
        self.assertFalse(self.fresh.posts)

    def test_auto_contract_is_unique_scoped_and_currency_checked(self):
        from pool_service.services.onec_trade_contracts import CONTRACTS, verify_auto_contract
        self.fresh.objects[SUPPLIER][0]["ВестиРасчетыПоДоговорам"] = True
        card = {"Owner": self.fresh.supplier, "Owner_Type": "StandardODATA." + SUPPLIER,
                "Организация_Key": self.fresh.organ, "ВалютаРасчетов_Key": self.fresh.currency, "Недействителен": False,
                "ВидДоговора": "СПоставщиком", "ДатаДоговора": "0001-01-01T00:00:00", "СрокДействия": "0001-01-01T00:00:00"}
        self.fresh.seed(CONTRACTS, **{**card, "Owner": str(uuid4())})
        self.fresh.seed(CONTRACTS, **{**card, "Организация_Key": str(uuid4())})
        self.fresh.seed(CONTRACTS, **{**card, "Недействителен": True})
        self.fresh.seed(CONTRACTS, **card, DeletionMark=True)
        self.fresh.seed(CONTRACTS, **{**card, "ВидДоговора": "СПокупателем"})
        self.fresh.seed(CONTRACTS, **{**card, "ДатаДоговора": "2026-12-02T00:00:00"})
        self.fresh.seed(CONTRACTS, **{**card, "СрокДействия": "2026-11-30T00:00:00"})
        selected = self.fresh.seed(CONTRACTS, **card)
        body = self.compile()
        self.assertEqual(body["Договор_Key"], selected)
        approved = deepcopy(self.writer.trade_contract_source)
        verify_auto_contract(self.writer, ORDER, body, approved)
        self.fresh.objects[CONTRACTS][-1]["ВалютаРасчетов_Key"] = str(uuid4())
        with self.assertRaisesRegex(WriteError, "изменился"):
            verify_auto_contract(self.writer, ORDER, body, approved)
        with self.assertRaisesRegex(WriteError, "Валюта"):
            self.compile()
        self.fresh.objects[CONTRACTS][-1]["ВалютаРасчетов_Key"] = self.fresh.currency
        self.fresh.seed(CONTRACTS, **card)
        with self.assertRaisesRegex(WriteError, "несколько"):
            self.compile()
        self.args["fields"] = {"Договор_Key": selected}
        self.assertEqual(self.compile()["Договор_Key"], selected)
        self.assertIsNone(self.writer.trade_contract_source)
        self.assertFalse(self.fresh.posts)

    def test_auto_contract_requires_matching_kind_and_valid_dates(self):
        from pool_service.services.onec_trade_contracts import CONTRACTS, verify_auto_contract
        self.fresh.objects[SUPPLIER][0]["ВестиРасчетыПоДоговорам"] = True
        key = self.fresh.seed(CONTRACTS, Owner=self.fresh.supplier, Owner_Type="StandardODATA." + SUPPLIER,
            Организация_Key=self.fresh.organ, ВалютаРасчетов_Key=self.fresh.currency, Недействителен=False,
            ВидДоговора="СПокупателем", ДатаДоговора="2026-12-01T00:00:00", СрокДействия="2026-12-01T00:00:00")
        card = self.fresh.objects[CONTRACTS][0]
        with self.assertRaisesRegex(WriteError, "договор"):
            self.compile()
        self.args["document_type"] = CUSTOMER_ORDER
        self.args["tax"].pop("default_rate")
        body = self.compile()
        self.assertEqual(body["Договор_Key"], key)
        approved = deepcopy(self.writer.trade_contract_source)
        for field, value in (("ДатаДоговора", "2026-12-02T00:00:00"), ("СрокДействия", "2026-11-30T00:00:00"),
                             ("СрокДействия", None), ("ДатаДоговора", "2026-12-01T00:00:00Z")):
            old = card[field]
            card[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(WriteError):
                self.compile()
            card[field] = old
        # A still-valid changed end date must invalidate the approved source too.
        card["СрокДействия"] = "2026-12-31T00:00:00"
        with self.assertRaisesRegex(WriteError, "изменился"):
            verify_auto_contract(self.writer, CUSTOMER_ORDER, body, approved)
        card["СрокДействия"] = "0001-01-01T00:00:00"
        self.assertEqual(self.compile()["Договор_Key"], key)
        self.assertFalse(self.fresh.posts)

    def test_explicit_sales_rate_matches_actual_document_date(self):
        self.args["document_type"] = CUSTOMER_ORDER
        self.writer.latest.return_value = None
        self.args["fields"] = {"Date": "2025-12-31T12:00:00"}
        with self.assertRaises(WriteError):
            self.compile()
        self.args["tax"]["default_rate"] = "20%"
        self.assertEqual(self.compile()["Запасы"][0]["СтавкаНДС_Key"], self.rates[20])
        self.args["fields"]["Date"] = "2018-12-31T12:00:00"
        with self.assertRaisesRegex(WriteError, "до 2019"):
            self.compile()

    def test_explicit_sales_rate_never_replaces_failed_or_contradictory_policy(self):
        self.args["document_type"] = CUSTOMER_ORDER
        for error in (AccessDenied("denied"), TransportFailure("unavailable"), WriteError("ambiguous")):
            self.writer.latest.side_effect = error
            with self.subTest(error=type(error)), self.assertRaises(type(error)):
                self.compile()
        self.writer.latest.side_effect = None
        for changes in ({}, {"ПрименяетсяОсвобождениеОтУплатыНДС": True},
                        {"СтавкаНалогообложенияПриУСН": "unknown"}, {"Организация_Key": str(uuid4())}):
            self.writer.latest.return_value = {**self.policy, **changes}
            with self.subTest(changes=changes), self.assertRaises(WriteError):
                self.compile()
        self.writer.latest.return_value = {**self.policy, "СтавкаНалогообложенияПриУСН": "Общая"}
        self.compile()
        self.assertEqual(self.writer.sales_vat_source, "onec_policy")
        self.assertFalse(self.fresh.posts)

    def test_currency_contract_and_stock_required(self):
        args = deepcopy(self.args)
        args.pop("currency")
        with self.assertRaisesRegex(WriteError, "валюту"):
            self.compile(args)
        args = deepcopy(self.args)
        args["document_type"] = "Document_ПриходнаяНакладная"
        with self.assertRaisesRegex(WriteError, "склад"):
            self.compile(args)
        self.fresh.objects[SUPPLIER][0]["ВестиРасчетыПоДоговорам"] = True
        with self.assertRaisesRegex(WriteError, "договор"):
            self.compile()

    def test_bad_numeric_totals_discount_and_rate_never_pass(self):
        for field, value in (("Цена", "-1"), ("Количество", "0"), ("СуммаНДС", "0"), ("Всего", "123"), ("Сумма", "0")):
            args = deepcopy(self.args)
            args.pop("lines")
            args["tables"] = {"Запасы": [{"Номенклатура_Key": self.item, "Количество": "2", "Цена": "61", field: value}]}
            with self.subTest(field=field), self.assertRaises(WriteError):
                self.compile(args)
        self.args["lines"][0]["vat_rate"] = "unknown"
        with self.assertRaises(WriteError):
            self.compile()

    def test_catalog_tax_category_is_explicit_and_not_seller_percent(self):
        item = {"name": "Тест", "unit": "шт", "article": "NEW", "vat_category": "Общая", "item_type": "Услуга"}
        body = _item_payload(self.writer, nomenclature_intent(item), str(uuid4()))
        self.assertEqual((body["ВидСтавкиНДС"], body["ТипНоменклатуры"]), ("Общая", "Услуга"))
        self.assertNotIn("СтавкаНДС_Key", body)
        item.pop("vat_category")
        with self.assertRaisesRegex(WriteError, "вид НДС"):
            _item_payload(self.writer, nomenclature_intent(item), str(uuid4()))

    def test_financial_readback_detects_missing_or_changed_tax(self):
        body = self.compile()
        actual = deepcopy(body["Запасы"])
        declared = SCHEMA[ORDER]["Запасы"]
        self.assertTrue(_same_value(self.writer, declared, actual, body["Запасы"]))
        actual[0]["СуммаНДС"] = "0"
        self.assertFalse(_same_value(self.writer, declared, actual, body["Запасы"]))
        require_complete_snapshot(ORDER, body)
        body["Запасы"][0].pop("СуммаНДС")
        with self.assertRaises(WriteError):
            require_complete_snapshot(ORDER, body)

    def test_latest_register_uses_bounded_ordered_date_scope(self):
        import json
        fresh = FreshWriter(self.config)
        rows = [self.policy, {**self.policy, "Period": "2025-01-01T00:00:00"}]
        with patch.object(fresh, "_call", return_value=(json.dumps({"value": rows}).encode(), None)) as call:
            self.assertEqual(seller_policy(fresh, self.fresh.organ, "2026-12-01T12:00:00"), "ПониженнаяУСН")
            self.assertEqual(call.call_args.kwargs["query"]["$orderby"], "Period desc")
            self.assertEqual(call.call_args.kwargs["query"]["$top"], "2")
            rows[1]["Period"] = rows[0]["Period"]
            call.return_value = (json.dumps({"value": rows}).encode(), None)
            with self.assertRaises(WriteError):
                seller_policy(fresh, self.fresh.organ, "2026-12-01T12:00:00")

    def test_partial_policy_page_never_proves_absence_or_uniqueness(self):
        fresh = FreshWriter(self.config)
        for rows in ([], [self.policy]):
            payload = {"value": rows, "odata.nextLink": BASE + POLICY + "?$skiptoken=next"}
            with self.subTest(rows=len(rows)), patch.object(fresh, "_call", return_value=(json.dumps(payload).encode(), None)):
                with self.assertRaisesRegex(WriteError, "неполная история"):
                    seller_policy(fresh, self.fresh.organ, "2026-12-01T12:00:00", confirmed_general_rate="22")

    def test_typed_double_preserves_source_precision_before_multiplication(self):
        # Double metadata must not round an 8-place source price through Python float.
        from pool_service.services.onec_write_documents import scalar
        value = "123456789.12345678"
        self.assertEqual(scalar("Цена", "Edm.Double", value, self.writer), value)
        args = deepcopy(self.args)
        args.pop("lines")
        args["tables"] = {"Запасы": [{"Номенклатура_Key": self.item, "Количество": "0.01", "Цена": value}]}
        self.assertEqual(self.compile(args)["СуммаДокумента"], "1234567.89")

    def test_contract_ownership_currency_and_inactive_state(self):
        key = self.fresh.seed("Catalog_ДоговорыКонтрагентов", Owner=self.fresh.supplier,
            Owner_Type="StandardODATA.Catalog_Контрагенты", Организация_Key=self.fresh.organ,
            ВалютаРасчетов_Key=self.fresh.currency, Недействителен=False)
        self.args["fields"] = {"Договор_Key": key}
        self.assertEqual(self.compile()["Договор_Key"], key)
        contract = self.fresh.objects["Catalog_ДоговорыКонтрагентов"][0]
        for field in ("Owner", "Организация_Key", "ВалютаРасчетов_Key"):
            old = contract[field]
            contract[field] = str(uuid4())
            with self.subTest(field=field), self.assertRaises(WriteError):
                self.compile()
            contract[field] = old
        contract["Недействителен"] = True
        with self.assertRaises(WriteError):
            self.compile()

    def test_foreign_currency_requires_explicit_positive_rate_and_multiplicity(self):
        self.fresh.seed(CURRENCY, Code="840", Description="USD")
        self.args["currency"] = "840"
        with self.assertRaises(WriteError):
            self.compile()
        self.args["fields"] = {"Курс": "95.1234", "Кратность": 1}
        self.assertEqual(self.compile()["Курс"], "95.1234")

    def test_invalid_deleted_ambiguous_and_advance_rates_are_rejected(self):
        original = self.fresh.objects[VAT_RATES][-1]
        original["DeletionMark"] = True
        with self.assertRaises(WriteError):
            self.compile()
        original["DeletionMark"] = False
        self.fresh.objects[VAT_RATES].append({**original, "Ref_Key": str(uuid4())})
        with self.assertRaises(WriteError):
            self.compile()
        self.fresh.objects[VAT_RATES].pop()
        original["Расчетная"] = True
        args = deepcopy(self.args)
        args.pop("lines")
        args["tables"] = {"Запасы": [{"Номенклатура_Key": self.item, "Количество": "1", "Цена": "122", "СтавкаНДС_Key": original["Ref_Key"]}]}
        with self.assertRaisesRegex(WriteError, "прямая ставка"):
            self.compile(args)

    def test_discount_and_auxiliary_financial_tables_are_not_silently_ignored(self):
        args = deepcopy(self.args)
        args["tables"] = {"Расходы": [{"Номенклатура_Key": self.item, "Количество": "1", "Цена": "1"}]}
        with self.assertRaisesRegex(WriteError, "отдельного расчёта"):
            self.compile(args)

    def test_latest_future_or_other_organization_policy_is_rejected(self):
        self.policy["Организация_Key"] = str(uuid4())
        with self.assertRaisesRegex(WriteError, "другой организации"):
            seller_policy(self.writer, self.fresh.organ, "2026-01-01T00:00:00")
        import json
        fresh = FreshWriter(self.config)
        self.policy["Period"] = "2027-01-01T00:00:00"
        with patch.object(fresh, "_call", return_value=(json.dumps({"value": [self.policy]}).encode(), None)):
            with self.assertRaises(WriteError):
                fresh.latest(POLICY, list(self.policy), "", "2026-01-01T00:00:00")

    def test_compilation_reuses_rate_lookup_but_not_across_documents(self):
        self.args["lines"] *= 10
        with patch.object(self.writer, "active", wraps=self.writer.active) as active:
            self.compile()
            self.assertEqual(len([c for c in active.call_args_list if c.args[0] == VAT_RATES]), 1)
            self.compile()
            self.assertEqual(len([c for c in active.call_args_list if c.args[0] == VAT_RATES]), 2)

    def test_large_amount_fails_as_validation_error(self):
        from pool_service.services.onec_trade_tax import money
        with self.assertRaises(WriteError):
            money(Decimal("1e30"))

    def contract_currency_endpoint(self):
        """Model Fresh's fixed expansion without publishing its currency set."""
        contract_entity = "Catalog_ДоговорыКонтрагентов"
        key = self.fresh.seed(contract_entity, Owner=self.fresh.supplier,
            Owner_Type="StandardODATA.Catalog_Контрагенты", Организация_Key=self.fresh.organ,
            ВалютаРасчетов_Key=self.fresh.currency, Недействителен=False)
        self.args["fields"] = {"Договор_Key": key}
        self.writer.entities.pop(CURRENCY)
        for entity, navigation in [(contract_entity, "ВалютаРасчетов"), *[(entity, "ВалютаДокумента") for entity in TRADE]]:
            self.writer.edm_navigations[("StandardODATA." + entity, navigation)] = ("StandardODATA.CurrencyLink", "Currency")
        self.writer.edm_ends[("StandardODATA.CurrencyLink", "Currency")] = "StandardODATA." + CURRENCY
        row = {**self.fresh.objects[contract_entity][0], "ВалютаРасчетов": deepcopy(self.fresh.objects[CURRENCY][0])}
        payload = {"value": [row]}
        original_call = self.writer._call
        def call(method, path, *, query=None, body=None):
            if query and "$expand" in query:
                self.assertEqual((method, path), ("GET", contract_entity))
                self.assertEqual(query["$expand"], "ВалютаРасчетов")
                self.assertEqual(query["$top"], "2")
                self.assertEqual(query["$filter"], "Ref_Key eq guid'" + key + "'")
                self.assertNotIn("*", query["$select"])
                return json.dumps(payload).encode(), None
            return original_call(method, path, query=query, body=body)
        mock = self.enterContext(patch.object(self.writer, "_call", side_effect=call))
        return payload, mock

    def test_contract_navigation_resolves_currency_for_all_trade_documents(self):
        self.contract_currency_endpoint()
        for entity in sorted(TRADE):
            args = deepcopy(self.args)
            args["document_type"] = entity
            args["fields"]["СтруктурнаяЕдиница_Key"] = self.stock
            if entity in SALES:
                args["tax"].pop("default_rate")
            with self.subTest(entity=entity):
                body = self.compile(args)
                self.assertEqual(body["ВалютаДокумента_Key"], self.fresh.currency)
                self.assertEqual(Decimal(body["Курс"]), 1)
                self.assertEqual(body["Кратность"], 1)
                self.assertEqual(body["СуммаДокумента"], "122.00")
                self.assertFalse(body["Posted"])
        self.assertFalse(self.fresh.posts)

    def test_currency_expansion_rejects_missing_deleted_mismatched_or_untyped_values(self):
        payload, _ = self.contract_currency_endpoint()
        original = deepcopy(payload["value"][0]["ВалютаРасчетов"])
        invalid = [None, {"__deferred": {"uri": "https://untrusted.example/"}},
                   {**original, "DeletionMark": True}, {**original, "DeletionMark": 0},
                   {**original, "Ref_Key": str(uuid4())}, {**original, "Code": "840"},
                   {**original, "Code": 643}, {**original, "Code": "unknown"},
                   {**original, "Description": ""}, {k: v for k, v in original.items() if k != "Code"}]
        for currency in invalid:
            payload["value"][0]["ВалютаРасчетов"] = currency
            with self.subTest(currency=currency), self.assertRaises(WriteError):
                self.compile()
        self.assertFalse(self.fresh.posts)

    def test_currency_expansion_requires_exact_single_unchanged_contract(self):
        payload, _ = self.contract_currency_endpoint()
        original = deepcopy(payload["value"][0])
        for field in ("Ref_Key", "Owner", "Организация_Key", "ВалютаРасчетов_Key"):
            payload["value"] = [{**original, field: str(uuid4())}]
            with self.subTest(field=field), self.assertRaises(WriteError):
                self.compile()
        for rows in ([], [original, original], [{**original, "Недействителен": True}], [{**original, "DeletionMark": True}]):
            payload["value"] = rows
            with self.subTest(rows=len(rows)), self.assertRaises(WriteError):
                self.compile()
        payload["value"] = [original]
        payload["odata.nextLink"] = "https://untrusted.example/"
        with self.assertRaises(WriteError):
            self.compile()
        self.assertFalse(self.fresh.posts)

    def test_unpublished_currency_never_bypasses_contract_ownership_or_metadata(self):
        _, call = self.contract_currency_endpoint()
        contract = self.fresh.objects["Catalog_ДоговорыКонтрагентов"][0]
        contract["Организация_Key"] = str(uuid4())
        with self.assertRaisesRegex(WriteError, "Договор"):
            self.compile()
        self.assertFalse(any("$expand" in c.kwargs.get("query", {}) for c in call.call_args_list))
        contract["Организация_Key"] = self.fresh.organ
        self.writer.edm_ends[("StandardODATA.CurrencyLink", "Currency")] = "StandardODATA." + ITEMS
        with self.assertRaisesRegex(WriteError, "Вид валюты"):
            self.compile()
        self.args.pop("fields")
        with self.assertRaisesRegex(WriteError, "Справочник валют не опубликован"):
            self.compile()

    def test_contract_navigation_checks_explicit_currency_key_and_foreign_rates(self):
        payload, _ = self.contract_currency_endpoint()
        self.args.pop("currency")
        self.args["fields"]["ВалютаДокумента_Key"] = self.fresh.currency
        self.assertEqual(self.compile()["ВалютаДокумента_Key"], self.fresh.currency)
        self.args["fields"]["ВалютаДокумента_Key"] = str(uuid4())
        with self.assertRaisesRegex(WriteError, "Валюта договора"):
            self.compile()
        self.args["fields"].pop("ВалютаДокумента_Key")
        self.args["currency"] = "840"
        payload["value"][0]["ВалютаРасчетов"]["Code"] = "840"
        with self.assertRaises(WriteError):
            self.compile()
        self.args["fields"].update(Курс="95.12", Кратность=1)
        self.assertEqual(self.compile()["Курс"], "95.12")

    def configured_ruble_scope(self, **overrides):
        values = {"ONEC_ODATA_BASE_URL": BASE, "ONEC_ODATA_USERNAME": "test", "ONEC_ODATA_PASSWORD": "test",
                  "ONEC_ODATA_ORGANIZATION_GUIDS": [self.fresh.organ],
                  "ONEC_ODATA_PAYROLL_CURRENCY_CODE": "RUB", "ONEC_ODATA_PAYROLL_CURRENCY_GUID": self.fresh.currency,
                  "ONEC_ODATA_PAYROLL_AUTO_COVERAGE_GUIDS": self.fresh.organ}
        return override_settings(**{**values, **overrides})

    def test_confirmed_source_ruble_works_without_currency_collection_or_expansion(self):
        self.contract_currency_endpoint()
        with self.configured_ruble_scope(), patch("pool_service.services.onec_trade_currency._from_contract",
                side_effect=TransportFailure("1С ответила HTTP 400.")) as expansion:
            for entity in sorted(TRADE):
                args = deepcopy(self.args)
                args["document_type"] = entity
                args["fields"]["СтруктурнаяЕдиница_Key"] = self.stock
                if entity in SALES:
                    args["tax"].pop("default_rate")
                with self.subTest(entity=entity):
                    body = self.compile(args)
                    self.assertEqual(body["ВалютаДокумента_Key"], self.fresh.currency)
                    self.assertEqual((Decimal(body["Курс"]), body["Кратность"]), (1, 1))
                    self.assertEqual(body["СуммаДокумента"], "122.00")
                    self.assertFalse(body["Posted"])
            contract = self.fresh.objects["Catalog_ДоговорыКонтрагентов"][0]
            currency = resolve_currency(self.writer, {}, {"currency": "RUB"}, contract)
            self.assertEqual(currency["verification_source"], "configured_source_binding")
            self.assertNotIn("DeletionMark", currency)
            expansion.assert_not_called()
        self.assertFalse(self.fresh.posts)

    def test_configured_ruble_requires_matching_source_scope_and_acknowledgement(self):
        self.contract_currency_endpoint()
        invalid = [{"ONEC_ODATA_BASE_URL": BASE.replace("example", "other-example")},
                   {"ONEC_ODATA_ORGANIZATION_GUIDS": [str(uuid4())]},
                   {"ONEC_ODATA_ORGANIZATION_GUIDS": [self.fresh.organ, str(uuid4())]},
                   {"ONEC_ODATA_PAYROLL_AUTO_COVERAGE_GUIDS": ""},
                   {"ONEC_ODATA_PAYROLL_AUTO_COVERAGE_GUIDS": str(uuid4())},
                   {"ONEC_ODATA_PAYROLL_CURRENCY_CODE": "USD"},
                   {"ONEC_ODATA_PAYROLL_CURRENCY_GUID": ""}]
        for overrides in invalid:
            with self.subTest(overrides=overrides), self.configured_ruble_scope(**overrides), patch(
                    "pool_service.services.onec_trade_currency._from_contract", side_effect=WriteError("Нет live-подтверждения")):
                with self.assertRaises(WriteError):
                    self.compile()
        self.assertFalse(self.fresh.posts)

    def test_configured_ruble_rejects_contract_currency_intent_and_metadata_mismatches(self):
        self.contract_currency_endpoint()
        with self.configured_ruble_scope(ONEC_ODATA_PAYROLL_CURRENCY_GUID=str(uuid4())):
            with self.assertRaisesRegex(WriteError, "подтверждённой рублёвой"):
                self.compile()
        with self.configured_ruble_scope():
            for change in ({"currency": "840"}, {"currency": None, "key": str(uuid4())}):
                args = deepcopy(self.args)
                args["currency"] = change["currency"]
                if change.get("key"):
                    args.pop("currency")
                    args["fields"]["ВалютаДокумента_Key"] = change["key"]
                with self.subTest(change=change), self.assertRaisesRegex(WriteError, "Валюта договора"):
                    self.compile(args)
            self.writer.edm_ends[("StandardODATA.CurrencyLink", "Currency")] = "StandardODATA." + ITEMS
            with self.assertRaisesRegex(WriteError, "Вид валюты"):
                self.compile()
        self.assertFalse(self.fresh.posts)

    def test_configured_ruble_does_not_replace_contract_checks(self):
        self.contract_currency_endpoint()
        contract = self.fresh.objects["Catalog_ДоговорыКонтрагентов"][0]
        with self.configured_ruble_scope():
            for field, invalid in (("Owner", str(uuid4())), ("Организация_Key", str(uuid4())),
                                   ("Недействителен", True), ("DeletionMark", True)):
                original = contract[field]
                contract[field] = invalid
                with self.subTest(field=field), self.assertRaises(WriteError):
                    self.compile()
                contract[field] = original
            self.args.pop("fields")
            with self.assertRaisesRegex(WriteError, "Справочник валют не опубликован"):
                self.compile()
        self.assertFalse(self.fresh.posts)

    def test_published_currency_failure_never_uses_configured_binding(self):
        with self.configured_ruble_scope(), patch("pool_service.services.onec_trade_currency._configured_ruble") as binding:
            self.fresh.objects[CURRENCY][0]["DeletionMark"] = True
            with self.assertRaisesRegex(WriteError, "пометкой удаления"):
                self.compile()
            self.fresh.objects[CURRENCY][0]["DeletionMark"] = False
            original_call = self.writer._call
            def denied(method, path, **kwargs):
                if path == CURRENCY:
                    raise AccessDenied("1С отказала в доступе")
                return original_call(method, path, **kwargs)
            with patch.object(self.writer, "_call", side_effect=denied), self.assertRaises(AccessDenied):
                self.compile()
            binding.assert_not_called()
        self.assertFalse(self.fresh.posts)

    def test_currency_navigation_transport_error_names_the_failed_stage(self):
        self.contract_currency_endpoint()
        original_call = self.writer._call
        def failed(method, path, **kwargs):
            if "$expand" in kwargs.get("query", {}):
                raise TransportFailure("1С ответила HTTP 400.")
            return original_call(method, path, **kwargs)
        with patch.object(self.writer, "_call", side_effect=failed), self.assertRaisesRegex(
                TransportFailure, "валюту договора через OData.*HTTP 400"):
            self.compile()
        self.assertFalse(self.fresh.posts)
