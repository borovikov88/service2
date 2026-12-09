"""Synthetic retail/discount calculations and write-fence regressions, no live data."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase, TestCase, override_settings

from pool_service.onec_draft_models import OneCDraftRequest, OneCWriteFence
from pool_service.services import onec_write_requests as writes
from pool_service.services.onec_draft_intent import document_intent, InvalidIntent
from pool_service.services.onec_sales_pricing import PRICES, PRICE_TYPES, PERCENT, DISCOUNT, verify_sales_prices
from pool_service.services.onec_write_connection import WriteError, TransportFailure
from pool_service.services.onec_write_documents import document_payload
from pool_service.tests.test_onec_trade_tax import TradeTaxTests, CUSTOMER_ORDER
from pool_service.tests.test_onec_sales_vat import ExplicitSalesVatMcpTests


class RetailCalculationTests(SimpleTestCase):
    setUp = TradeTaxTests.setUp

    def sale(self, *, price=None, discount="10", quantity="3"):
        args = deepcopy(self.args)
        args["document_type"] = CUSTOMER_ORDER
        args["tax"] = {"price_includes_vat": True}
        args["lines"][0].update(quantity=quantity, discount_percent=discount)
        args["lines"][0].pop("price")
        if price is not None:
            args["lines"][0]["price"] = price
        return args

    def compile(self, args):
        return document_payload(self.writer, args["document_type"], document_intent(args), str(uuid4()),
                                datetime(2026, 12, 1, tzinfo=timezone.utc))

    def price(self, value="200", **changes):
        self.fresh.objects[PRICES][0].update(Цена=value, **changes)

    def test_auto_retail_price_manual_discount_and_vat(self):
        self.price()
        args = self.sale()
        args["tax"].update(expected_total="540", expected_vat="25.71")
        body = self.compile(args)
        row = body["Запасы"][0]
        self.assertEqual(body["ВидЦен_Key"], self.fresh.retail)
        self.assertEqual(row["Цена"], "200")
        self.assertEqual(row[PERCENT], "10")
        self.assertEqual(row[DISCOUNT], "60.00")
        self.assertEqual(row["Сумма"], "540.00")
        self.assertEqual(row["СуммаНДС"], "25.71")
        self.assertEqual(row["СуммаАвтоматическойСкидки"], "0")
        self.assertFalse(self.fresh.posts)

    def test_old_or_discounted_explicit_price_rejected_including_typed_rows(self):
        self.price("220")
        for price in ("200", "198", "0"):
            with self.subTest(price=price), self.assertRaisesRegex(WriteError, "розничная цена.*220"):
                self.compile(self.sale(price=price))
        args = self.sale()
        args.pop("lines")
        args["tables"] = {"Запасы": [{"Номенклатура": self.item,
            "Номенклатура_Type": "StandardODATA.Catalog_Номенклатура", "Количество": "3", "Цена": "198", PERCENT: "10"}]}
        with self.assertRaisesRegex(WriteError, "розничная цена"):
            self.compile(args)
        self.assertFalse(self.fresh.posts)

    def test_effective_date_characteristic_and_unit_are_exact(self):
        self.price("100")
        original = deepcopy(self.fresh.objects[PRICES][0])
        for changed in ({"Period": "2026-11-30T00:00:00", "Цена": "120"},
                        {"Period": "2026-12-02T00:00:00", "Цена": "900"},
                        {"Period": "2026-11-30T00:00:00", "Характеристика_Key": str(uuid4()), "Цена": "901"},
                        {"Period": "2026-11-30T00:00:00", "ЕдиницаИзмерения": str(uuid4()), "Цена": "902"}):
            self.fresh.objects[PRICES].append({**original, **changed})
        self.assertEqual(self.compile(self.sale())["Запасы"][0]["Цена"], "120")

    def test_missing_inactive_zero_and_ambiguous_prices_fail_closed(self):
        original = deepcopy(self.fresh.objects[PRICES])
        for rows in ([], [{**original[0], "Актуальность": False}],
                     [{**original[0], "Цена": "0"}], [original[0], original[0]],
                     [original[0], {**original[0], "Period": original[0]["Period"] + ".000000"}]):
            self.fresh.objects[PRICES] = deepcopy(rows)
            with self.subTest(rows=len(rows)), self.assertRaises((WriteError, TransportFailure)):
                self.compile(self.sale())
        self.assertFalse(self.fresh.posts)

    def test_empty_record_currency_inherits_only_checked_single_currency_kind(self):
        self.price(ВалютаЦены_Key="00000000-0000-0000-0000-000000000000")
        self.assertEqual(self.compile(self.sale())["СуммаДокумента"], "540.00")
        self.fresh.objects[PRICE_TYPES][0]["НесколькоВалютДляЦен"] = True
        with self.assertRaisesRegex(WriteError, "Валюта"):
            self.compile(self.sale())

    def test_bounded_characteristic_selection_never_filters_empty_reference_in_fresh(self):
        original_call = self.writer._call
        def guarded(method, entity, **kwargs):
            if entity == PRICES:
                self.assertNotIn("Характеристика_Key", kwargs["query"]["$filter"])
                self.assertEqual(kwargs["query"]["$top"], "21")
            return original_call(method, entity, **kwargs)
        with patch.object(self.writer, "_call", side_effect=guarded):
            self.compile(self.sale())
        original = deepcopy(self.fresh.objects[PRICES][0])
        # A tie at the window boundary could hide another price for our characteristic.
        self.fresh.objects[PRICES] += [{**original, "Характеристика_Key": str(uuid4())} for _ in range(20)]
        with self.assertRaisesRegex(WriteError, "неполон"):
            self.compile(self.sale())
        # A strictly older boundary proves the latest match without a full history dump.
        for row in self.fresh.objects[PRICES][1:]:
            row["Period"] = "2019-01-01T00:00:00"
        self.assertEqual(self.compile(self.sale())["Запасы"][0]["Цена"], "61")

    def test_price_kind_currency_and_tax_mode_cannot_change(self):
        kind = self.fresh.objects[PRICE_TYPES][0]
        original = deepcopy(kind)
        for field, value in (("Недействителен", True), ("РассчитыватьАвтоматически", True),
                             ("ВалютаЦены_Key", str(uuid4())), ("ЦенаВключаетНДС", False),
                             ("Description", "Оптовая цена")):
            kind.update(original)
            kind[field] = value
            with self.subTest(field=field), self.assertRaises(WriteError):
                self.compile(self.sale())
        kind.update(original)
        self.price(ВалютаЦены_Key=str(uuid4()))
        with self.assertRaisesRegex(WriteError, "Валюта"):
            self.compile(self.sale())

    def test_rounding_zero_full_discount_and_exclusive_vat(self):
        self.price("0.05")
        row = self.compile(self.sale())["Запасы"][0]
        self.assertEqual(row[DISCOUNT], "0.02")
        self.assertEqual(row["Сумма"], "0.13")
        self.price("200")
        for percent, amount in (("0", "600.00"), ("100", "0.00")):
            self.assertEqual(self.compile(self.sale(discount=percent))["СуммаДокумента"], amount)
        args = self.sale()
        args["tax"]["price_includes_vat"] = False
        self.fresh.objects[PRICE_TYPES][0]["ЦенаВключаетНДС"] = False
        self.assertEqual(self.compile(args)["СуммаДокумента"], "567.00")

    def test_typed_manual_discount_amount_and_other_discounts_checked(self):
        self.price()
        args = self.sale()
        args.pop("lines")
        row = {"Номенклатура": self.item, "Номенклатура_Type": "StandardODATA.Catalog_Номенклатура",
               "Количество": "3", "Цена": "200", PERCENT: "10", DISCOUNT: "60"}
        args["tables"] = {"Запасы": [row]}
        self.assertEqual(self.compile(args)["СуммаДокумента"], "540.00")
        row[DISCOUNT] = "59"
        with self.assertRaisesRegex(WriteError, "СуммаСкидкиНаценки"):
            self.compile(args)
        row[DISCOUNT] = "60"
        row["ПроцентАвтоматическойСкидки"] = "1"
        with self.assertRaisesRegex(WriteError, "Автоматические"):
            self.compile(args)
        for value in ("101", "-1", "NaN", 10):
            with self.subTest(value=value), self.assertRaises(InvalidIntent):
                document_intent(self.sale(discount=value))

    def test_frozen_unattempted_price_source_must_still_match(self):
        body = self.compile(self.sale())
        digest = self.writer.sales_price_source_digest
        verify_sales_prices(self.writer, CUSTOMER_ORDER, body, digest)
        self.price("62")
        with self.assertRaisesRegex(WriteError, "розничная цена"):
            verify_sales_prices(self.writer, CUSTOMER_ORDER, body, digest)
        with self.assertRaisesRegex(WriteError, "Старый план"):
            verify_sales_prices(self.writer, CUSTOMER_ORDER, body, None)


@override_settings(**ExplicitSalesVatMcpTests._overridden_settings)
class RetailMcpTests(TestCase):
    token = ExplicitSalesVatMcpTests.token
    map_user = ExplicitSalesVatMcpTests.map_user
    rpc = ExplicitSalesVatMcpTests.rpc
    call = ExplicitSalesVatMcpTests.call
    confirmation_link = ExplicitSalesVatMcpTests.confirmation_link
    start = ExplicitSalesVatMcpTests.start
    confirm = ExplicitSalesVatMcpTests.confirm

    def setUp(self):
        ExplicitSalesVatMcpTests.setUp(self)
        self.confirm()
        self.args["lines"][0].pop("price")
        self.args["lines"][0]["discount_percent"] = "10"
        self.args["tax"].update(expected_total="109.80", expected_vat="19.80")

    def test_retail_receipt_uncertain_retry_preserves_original_price_and_discount(self):
        self.fresh.lose_response = True
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.assertEqual(len(self.fresh.posts), 1)
        self.fresh.objects[PRICES][0]["Цена"] = "88"
        result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        receipt = result["structuredContent"]["results"][0]
        line = receipt["amounts"]["lines"][0]
        self.assertEqual(receipt["sales_price_source"], "onec_retail_register")
        self.assertEqual(Decimal(line["price"]), 61)
        self.assertEqual(Decimal(line["discount_percent"]), 10)
        self.assertEqual(Decimal(line["discount_amount"]), Decimal("12.20"))
        self.assertEqual(len(self.fresh.posts), 1)

    def test_price_change_after_snapshot_stops_first_post(self):
        original = writes._document_snapshot
        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            self.fresh.objects[PRICES][0]["Цена"] = "88"
            return result
        with patch.object(writes, "_document_snapshot", side_effect=changed):
            self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.assertFalse(self.fresh.posts)

    def test_manual_discount_readback_mismatch_is_not_success(self):
        original = writes.FreshWriter.create
        def changed(writer, entity, body):
            result = original(writer, entity, body)
            self.fresh.objects[entity][-1]["Запасы"][0][PERCENT] = "0"
            return result
        with patch.object(writes.FreshWriter, "create", changed):
            self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.assertEqual(len(self.fresh.posts), 1)

    def test_old_unattempted_snapshot_requires_repreparation(self):
        original = writes._document_snapshot
        def old_snapshot(*args, **kwargs):
            result = original(*args, **kwargs)
            request = args[0]
            request.document_snapshot.pop("sales_pricing_version", None)
            request.document_snapshot.pop("sales_price_source_digest", None)
            request.save(update_fields=["document_snapshot"])
            return result
        with patch.object(writes, "_document_snapshot", side_effect=old_snapshot):
            result = self.call("create_1c_document", self.args)
        self.assertTrue(result.get("isError"), result)
        self.assertIn("Старый план продажи", str(result))
        self.assertFalse(self.fresh.posts)

    def test_preexisting_attempt_without_pricing_version_can_reconcile(self):
        self.fresh.lose_response = True
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        request = OneCDraftRequest.objects.get(kind="document")
        request.document_snapshot.pop("sales_pricing_version")
        request.document_snapshot.pop("sales_price_source_digest")
        request.save(update_fields=["document_snapshot"])
        self.fresh.objects[PRICES].clear()
        self.assertFalse(self.call("create_1c_document", self.args).get("isError"))
        self.assertEqual(len(self.fresh.posts), 1)

    def legacy_attempt(self, *, mismatch=False, verified=False):
        self.args["lines"][0].pop("discount_percent")
        self.args["lines"][0]["price"] = "61"
        self.args["tax"].update(expected_total="122", expected_vat="22")
        self.fresh.lose_response = not verified
        self.call("create_1c_document", self.args)
        request = OneCDraftRequest.objects.get(kind="document")
        body = request.document_snapshot["body"]
        body.pop("ВидЦен_Key")
        for line in body["Запасы"]:
            for name in list(line):
                if "Скидк" in name:
                    line.pop(name)
        request.document_snapshot.pop("sales_pricing_version")
        request.document_snapshot.pop("sales_price_source_digest")
        request.save(update_fields=["document_snapshot"])
        # Model the pre-release content fence, without rewriting the runtime implementation.
        fence = OneCWriteFence.objects.get(request=request)
        writer = writes.FreshWriter(writes.integration_config())
        old_key = writes._fence_key(writer, CUSTOMER_ORDER, writes._identity(request, CUSTOMER_ORDER, body))
        fence.delete()
        fence.pk, fence.mismatch = old_key, mismatch
        fence.save(force_insert=True)
        self.fresh.lose_response = False
        return request, fence

    def test_old_unknown_fence_blocks_equivalent_new_chat_and_omitted_price(self):
        old, fence = self.legacy_attempt()
        self.confirm(chat="chat-b")
        self.args["lines"][0].pop("price")
        result = self.call("create_1c_document", self.args, chat="chat-b")
        self.assertTrue(result.get("isError"), result)
        self.assertIn("прежняя попытка", str(result))
        self.assertEqual(len(self.fresh.posts), 1)
        fence.refresh_from_db()
        self.assertIsNone(fence.verified_at)
        old.refresh_from_db()
        self.assertNotIn("sales_pricing_version", old.document_snapshot)

    def test_old_mismatch_fence_blocks_equivalent_new_request(self):
        _old, fence = self.legacy_attempt(mismatch=True)
        self.args["lines"][0].pop("price")
        result = self.call("create_1c_document", self.args)
        self.assertTrue(result.get("isError"), result)
        self.assertIn("прежняя попытка", str(result))
        self.assertEqual(len(self.fresh.posts), 1)
        fence.refresh_from_db()
        self.assertTrue(fence.mismatch)

    def test_legacy_guard_does_not_block_a_different_order(self):
        self.legacy_attempt(verified=True)
        self.args["details"] = "Отдельный синтетический заказ"
        result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(len(self.fresh.posts), 2)

    def test_schema_advertises_retail_and_separate_discount(self):
        tools = self.rpc("tools/list", {}).json()["result"]["tools"]
        tool = next(t for t in tools if t["name"] == "create_1c_document")
        self.assertIn("discount_percent", tool["inputSchema"]["properties"]["lines"]["items"]["properties"])
        self.assertIn("Не берите цену из прежних продаж", tool["description"])
