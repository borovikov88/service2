"""Synthetic invoice/order matching, exact scoped links and immutable sources."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from pool_service.services import onec_invoice_orders as orders
from pool_service.services.onec_write_connection import WriteError, TransportFailure
from pool_service.services.onec_write_documents import scalar
from pool_service.services.onec_write_validation import validate_links


class OrderWriter:
    def __init__(self, source, invoice):
        self.source = source
        self.config = SimpleNamespace(organization_guids=[source["Организация_Key"]])
        self.resolved = {}
        self.ended = str(uuid4())
        self.invoice = invoice
        self.entities = {orders.PROFILES[invoice][0]: SimpleNamespace(field_types=dict.fromkeys(orders.HEAD, "Edm.String"))}
        self.edm_aliases = {}

    def schema(self, entity, fields):
        return self.entities.get(entity, SimpleNamespace(field_types={}))

    def active(self, entity, fields, where, **kwargs):
        if entity.startswith("Catalog_Состояния"):
            return {"Ref_Key": self.ended, "PredefinedDataName": "Завершен"}
        return deepcopy(self.source)

    def _call(self, method, entity, **kwargs):
        assert method == "GET"
        return b'{"value": []}', None


class InvoiceOrderTests(SimpleTestCase):
    def setUp(self):
        self.item, self.unit, self.org, self.party, self.currency = [str(uuid4()) for _ in range(5)]
        self.line = {"LineNumber": 1, "Номенклатура_Key": self.item, "Количество": "2", "Цена": "10",
                     "ЕдиницаИзмерения": self.unit, "ЕдиницаИзмерения_Type": "StandardODATA.Catalog_КлассификаторЕдиницИзмерения"}
        self.source = {"Ref_Key": str(uuid4()), "Number": "SYNTH-ORDER", "Date": "2026-12-01T10:00:00", "Posted": True,
                       "DeletionMark": False, "Организация_Key": self.org, "Контрагент_Key": self.party,
                       "ВалютаДокумента_Key": self.currency, "Договор_Key": orders.EMPTY,
                       "СостояниеЗаказа_Key": orders.EMPTY, "Запасы": [deepcopy(self.line)]}
        self.body = {"Date": "2026-12-02T10:00:00", "Организация_Key": self.org, "Контрагент_Key": self.party,
                     "ВалютаДокумента_Key": self.currency, "Запасы": [deepcopy(self.line)]}
        self.invoice = "Document_ПриходнаяНакладная"
        self.writer = OrderWriter(self.source, self.invoice)

    def compile(self, *, explicit=False, source=None, invoice=None):
        entity = invoice or self.invoice
        intent = {"fields": {"Заказ": self.source["Ref_Key"], "Заказ_Type": "StandardODATA." + orders.PROFILES[entity][0]}} if explicit else {}
        body = deepcopy(self.body)
        candidates = [source or self.source]
        with patch.object(orders, "_page", side_effect=lambda w, e, *a, **k: candidates if e == orders.PROFILES[entity][0] else []):
            orders.complete_invoice_order(self.writer, entity, body, intent)
        return body, intent

    def test_purchase_and_sale_link_header_basis_and_every_row(self):
        for invoice, (order, position, _states) in orders.PROFILES.items():
            with self.subTest(invoice=invoice):
                self.writer = OrderWriter(self.source, invoice)
                if invoice.endswith("РасходнаяНакладная"):
                    line = self.source["Запасы"][0]
                    line["Номенклатура"] = line.pop("Номенклатура_Key")
                    line["Номенклатура_Type"] = "StandardODATA.Catalog_Номенклатура"
                body, _intent = self.compile(invoice=invoice)
                self.assertEqual(body["Заказ"], self.source["Ref_Key"])
                self.assertEqual(body["ДокументОснование"], body["Заказ"])
                self.assertEqual(body[position], "ВШапке")
                self.assertEqual(body["Заказ_Type"], "StandardODATA." + order)
                self.assertEqual(body["Запасы"][0]["Заказ"], body["Заказ"])
                self.assertEqual(body["Запасы"][0]["НомерСтрокиДокументаОснования"], 1)

    def test_explicit_partial_keeps_invoice_price_and_checks_scope(self):
        self.body["Запасы"][0].update(Количество="1", Цена="195")
        body, _intent = self.compile(explicit=True)
        self.assertEqual(body["Запасы"][0]["Цена"], "195")
        for field in ("Организация_Key", "Контрагент_Key", "ВалютаДокумента_Key", "Договор_Key"):
            with self.subTest(field=field), patch.dict(self.source, {field: str(uuid4())}), self.assertRaises(WriteError):
                self.compile(explicit=True)

    def test_automatic_partial_and_two_matching_orders_require_selection(self):
        self.body["Запасы"][0]["Количество"] = "1"
        with self.assertRaisesRegex(WriteError, "частичной"):
            self.compile()
        self.body["Запасы"][0]["Количество"] = "2"
        with patch.object(orders, "_page", return_value=[self.source, {**self.source, "Ref_Key": str(uuid4())}]), self.assertRaisesRegex(WriteError, "несколько"):
            orders.complete_invoice_order(self.writer, self.invoice, deepcopy(self.body), {})

    def test_closed_future_and_wrong_item_unit_or_characteristic_are_rejected(self):
        for changes in ({"СостояниеЗаказа_Key": self.writer.ended}, {"Date": "2027-01-01T00:00:00"}, {"ОтмененныеЗапасы": [{}]}):
            with self.subTest(changes=changes), patch.dict(self.source, changes), self.assertRaises(WriteError):
                self.compile(explicit=True)
        for field in ("Номенклатура_Key", "ЕдиницаИзмерения", "Характеристика_Key"):
            with self.subTest(field=field), patch.dict(self.source["Запасы"][0], {field: str(uuid4())}), self.assertRaises(WriteError):
                self.compile(explicit=True)

    def test_duplicate_source_lines_do_not_get_arbitrary_assignment(self):
        self.source["Запасы"].append({**self.line, "LineNumber": 2})
        with self.assertRaisesRegex(WriteError, "распределение"):
            self.compile()
        with self.assertRaises(WriteError):
            self.compile(explicit=True)
        self.body["Запасы"][0]["НомерСтрокиДокументаОснования"] = 2
        body, _intent = self.compile(explicit=True)
        self.assertEqual(body["Запасы"][0]["НомерСтрокиДокументаОснования"], 2)

    def test_quantity_above_order_is_not_silently_left_unlinked(self):
        self.body["Запасы"][0]["Количество"] = "3"
        with self.assertRaisesRegex(WriteError, "количество"):
            self.compile()
        with self.assertRaises(WriteError):
            self.compile(explicit=True)

    def test_existing_invoice_or_row_requires_explicit_partial_choice(self):
        def page(w, entity, *args, **kwargs):
            return [self.source] if entity == orders.PROFILES[self.invoice][0] else [{"Ref_Key": str(uuid4()), "Date": "2026-12-01T00:00:00"}]
        with patch.object(orders, "_page", side_effect=page), self.assertRaisesRegex(WriteError, "уже есть"):
            orders.complete_invoice_order(self.writer, self.invoice, deepcopy(self.body), {})
        with patch.object(self.writer, "_call", return_value=(b'{"value": [{"Ref_Key": "prior"}]}', None)), self.assertRaisesRegex(WriteError, "строки других"):
            self.compile()

    def test_incomplete_search_never_proves_unique_order(self):
        for raw in (b'{"value": [], "odata.nextLink": "next"}', b'{"value": [{}]}'):
            with self.subTest(raw=raw), patch.object(self.writer, "_call", return_value=(raw, None)), self.assertRaises((WriteError, TransportFailure)):
                orders._page(self.writer, orders.PROFILES[self.invoice][0], orders.HEAD, "test", limit=20)

    def test_source_change_after_snapshot_is_rejected(self):
        body, intent = self.compile(explicit=True)
        approved = deepcopy(self.writer.invoice_order_source)
        orders.verify_invoice_order(self.writer, self.invoice, body, intent, approved)
        self.source["Запасы"][0]["Количество"] = "3"
        with self.assertRaisesRegex(WriteError, "изменился"):
            orders.verify_invoice_order(self.writer, self.invoice, body, intent, approved)

    def test_links_are_allowed_only_for_exact_owner_field_and_order(self):
        for invoice, (order, _position, _states) in orders.PROFILES.items():
            target = "StandardODATA." + order
            for field in ("Заказ_Type", "ДокументОснование_Type"):
                self.assertEqual(scalar(field, "Edm.String", target, OrderWriter(self.source, invoice)), target)
                self.assertTrue(orders.permitted_link("StandardODATA." + invoice, field, target))
                self.assertFalse(orders.permitted_link("StandardODATA.Document_ПеремещениеЗапасов", field, target))
            with self.assertRaises(WriteError):
                validate_links(self.writer, "StandardODATA.Document_ПеремещениеЗапасов", {}, {"Заказ": self.source["Ref_Key"], "Заказ_Type": target})
