"""MCP invoice regression: scoped order, accounts, first POST and uncertain retry."""
from copy import deepcopy
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree as ET

from django.test import TestCase, override_settings

from pool_service.onec_draft_models import OneCDraftRequest, OneCWriteFence
from pool_service.services import onec_write_requests as writes
from pool_service.services.onec_invoice_orders import PROFILES, EMPTY
from pool_service.services.onec_nomenclature_accounts import ACCOUNT_FIELDS
from pool_service.tests import test_onec_chat_identity as chat
from pool_service.tests import test_onec_sales_vat as sales_vat
from pool_service.tests.test_onec_trade_tax import CUSTOMER_ORDER, CUSTOMER_STOCK, CUSTOMER_STOCK_ROW
from pool_service.tests.test_onec_writes import BASE, SCHEMA, ORDER, ITEMS, LOCATIONS, LINE, G, S, B, D, N, CAT, xml_schema

RECEIPT = "Document_ПриходнаяНакладная"
INVOICE_LINE = {**LINE, "СтавкаНДС_Key": G, "СуммаНДС": N, "СтруктурнаяЕдиница_Key": G,
                "Заказ": S, "Заказ_Type": S, "НомерСтрокиДокументаОснования": "Edm.Int64"}


def invoice_schema():
    root = ET.fromstring(xml_schema({CUSTOMER_STOCK_ROW: CUSTOMER_STOCK,
        **{entity + "_Запасы_RowType": INVOICE_LINE for entity in PROFILES}}))
    for entity in (ORDER, CUSTOMER_ORDER, *PROFILES):
        node = root.find(f"{chat.EDM}EntityType[@Name='{entity}']")
        name = entity + "Author"
        ET.SubElement(node, chat.EDM + "NavigationProperty", Name="Автор", Relationship="StandardODATA." + name,
                      FromRole="Document", ToRole="User")
        link = ET.SubElement(root, chat.EDM + "Association", Name=name)
        ET.SubElement(link, chat.EDM + "End", Role="Document", Type="StandardODATA." + entity, Multiplicity="*")
        ET.SubElement(link, chat.EDM + "End", Role="User", Type="StandardODATA." + chat.USERS, Multiplicity="0..1")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@override_settings(ONEC_MCP_DIRECT_DRAFTS_ENABLED=True, ONEC_MCP_CHAT_IDENTITY_ENABLED=True,
    SITE_URL=chat.SITE, ADVISOR_FINANCE_MCP_AUTH_ISSUER=chat.SITE,
    ONEC_ODATA_BASE_URL=BASE, ONEC_ODATA_USERNAME="reader", ONEC_ODATA_PASSWORD="test-read",
    ONEC_MCP_DRAFT_USERNAME="draft-service", ONEC_MCP_DRAFT_PASSWORD="test-write")
class InvoiceOrderMcpTests(TestCase):
    token = chat.ChatIdentityTests.token
    map_user = chat.ChatIdentityTests.map_user
    rpc = chat.ChatIdentityTests.rpc
    call = chat.ChatIdentityTests.call
    confirmation_link = chat.ChatIdentityTests.confirmation_link
    start = chat.ChatIdentityTests.start
    confirm = chat.ChatIdentityTests.confirm

    def setUp(self):
        additions = {}
        for invoice, (_order, position, states) in PROFILES.items():
            additions[invoice] = {**SCHEMA[ORDER], "Автор_Key": G, "Заказ": S, "Заказ_Type": S,
                "ДокументОснование": S, "ДокументОснование_Type": S, position: S,
                "СтруктурнаяЕдиница_Key": G, "ПоложениеСклада": S,
                "Запасы": "Collection(StandardODATA." + invoice + "_Запасы_RowType)"}
            additions[invoice + "_Запасы"] = {"Ref_Key": G, **INVOICE_LINE}
            additions[states] = {**CAT, "PredefinedDataName": S}
        self.enterContext(patch.dict(SCHEMA, additions))
        sales_vat.ExplicitSalesVatMcpTests.setUp(self)
        self.enterContext(patch("pool_service.tests.test_onec_writes.xml_schema", side_effect=invoice_schema))
        self.stock = self.fresh.seed(LOCATIONS, Description="Тестовый склад")
        self.item = self.fresh.objects[ITEMS][0]["Ref_Key"]
        self.args.update(document_type=RECEIPT, source_number="SYNTH-INVOICE", source_date="2026-12-01")
        self.args["fields"]["СтруктурнаяЕдиница_Key"] = self.stock
        for _invoice, (_order, _position, states) in PROFILES.items():
            self.fresh.seed(states, Description="Завершен", PredefinedDataName="Завершен")
        self.source = self.add_order(ORDER)

    def add_order(self, entity):
        item = {"Номенклатура_Key": self.item} if entity == ORDER else {
            "Номенклатура": self.item, "Номенклатура_Type": "StandardODATA.Catalog_Номенклатура"}
        return self.fresh.seed(entity, Number="SYNTH-ORDER", Date="2026-11-30T12:00:00", Posted=True,
            Организация_Key=self.fresh.organ, Контрагент_Key=self.fresh.supplier,
            ВалютаДокумента_Key=self.fresh.currency, Договор_Key=EMPTY, СостояниеЗаказа_Key=EMPTY,
            Запасы=[{"LineNumber": 1, **item, "Количество": "2", "Цена": "10", "ЕдиницаИзмерения": self.fresh.unit,
                     "ЕдиницаИзмерения_Type": "StandardODATA.Catalog_КлассификаторЕдиницИзмерения"}])

    def test_purchase_and_sale_create_one_unposted_linked_document(self):
        self.confirm()
        for invoice in PROFILES:
            args = deepcopy(self.args)
            args["document_type"] = invoice
            if invoice != RECEIPT:
                self.add_order(CUSTOMER_ORDER)
            with self.subTest(invoice=invoice):
                result = self.call("create_1c_document", args)
                self.assertFalse(result.get("isError"), result)
                body = self.fresh.objects[invoice][0]
                self.assertFalse(body["Posted"])
                self.assertEqual(body["Заказ_Type"], "StandardODATA." + PROFILES[invoice][0])
                self.assertEqual(body["Заказ"], body["ДокументОснование"])
                self.assertEqual(body["Запасы"][0]["Заказ"], body["Заказ"])
                self.assertEqual(body["Запасы"][0]["НомерСтрокиДокументаОснования"], 1)
                self.assertEqual(body["Автор_Key"], self.author)
                self.assertFalse(self.call("create_1c_document", args).get("isError"))
                self.assertEqual(sum(entity == invoice for entity, _body in self.fresh.posts), 1)

    def test_accounts_changed_after_snapshot_block_first_post(self):
        self.confirm()
        original = writes._document_snapshot
        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            self.fresh.objects[ITEMS][0][ACCOUNT_FIELDS[0]] = EMPTY
            return result
        with patch.object(writes, "_document_snapshot", side_effect=changed):
            result = self.call("create_1c_document", self.args)
        self.assertTrue(result.get("isError"), result)
        self.assertFalse(self.fresh.posts)
        self.assertFalse(OneCWriteFence.objects.exists())

    def order_args(self, entity, number):
        args = deepcopy(self.args)
        args["document_type"] = entity
        args["source_number"] = number
        args["fields"].pop("СтруктурнаяЕдиница_Key")
        return args

    def test_orders_reject_each_empty_stock_account_before_preparing_a_write(self):
        self.confirm()
        card = self.fresh.objects[ITEMS][0]
        for entity in (ORDER, CUSTOMER_ORDER):
            for field in ACCOUNT_FIELDS:
                with self.subTest(entity=entity, field=field), patch.dict(card, {field: EMPTY}):
                    result = self.call("create_1c_document", self.order_args(entity, entity + field))
                    self.assertTrue(result.get("isError"), result)
                    self.assertIn(card["Description"], str(result))
                    self.assertIn("счета учёта", str(result))
                    self.assertFalse(self.fresh.posts)
                    self.assertFalse(OneCWriteFence.objects.exists())

    def test_order_accounts_changed_after_snapshot_block_first_post(self):
        self.confirm()
        original = writes._document_snapshot
        card = self.fresh.objects[ITEMS][0]
        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            card[ACCOUNT_FIELDS[0]] = EMPTY
            return result
        for entity in (ORDER, CUSTOMER_ORDER):
            with self.subTest(entity=entity), patch.dict(card), patch.object(writes, "_document_snapshot", side_effect=changed):
                result = self.call("create_1c_document", self.order_args(entity, entity))
                self.assertTrue(result.get("isError"), result)
                self.assertIn("счета учёта", str(result))
                self.assertFalse(self.fresh.posts)
                self.assertFalse(OneCWriteFence.objects.exists())

    def test_valid_orders_stay_unposted_and_retries_do_not_duplicate(self):
        self.confirm()
        for entity in (ORDER, CUSTOMER_ORDER):
            args = self.order_args(entity, entity)
            with self.subTest(entity=entity):
                for _attempt in range(2):
                    result = self.call("create_1c_document", args)
                    self.assertFalse(result.get("isError"), result)
                bodies = [body for posted_entity, body in self.fresh.posts if posted_entity == entity]
                self.assertEqual(len(bodies), 1)
                self.assertFalse(bodies[0]["Posted"])

    def test_orders_do_not_require_stock_accounts_for_services_or_work(self):
        self.confirm()
        card = self.fresh.objects[ITEMS][0]
        for entity in (ORDER, CUSTOMER_ORDER):
            for item_type in ("Услуга", "Работа"):
                with self.subTest(entity=entity, item_type=item_type), patch.dict(card, {
                        "ТипНоменклатуры": item_type, **dict.fromkeys(ACCOUNT_FIELDS, EMPTY)}):
                    result = self.call("create_1c_document", self.order_args(entity, entity + item_type))
                    self.assertFalse(result.get("isError"), result)
        self.assertEqual(len(self.fresh.posts), 4)

    def test_uncertain_order_post_is_reconciled_after_card_accounts_change(self):
        self.confirm()
        card = self.fresh.objects[ITEMS][0]
        for entity in (ORDER, CUSTOMER_ORDER):
            args = self.order_args(entity, entity)
            with self.subTest(entity=entity), patch.dict(card):
                self.fresh.lose_response = True
                self.assertTrue(self.call("create_1c_document", args).get("isError"))
                card[ACCOUNT_FIELDS[0]] = EMPTY
                result = self.call("create_1c_document", args)
                self.assertFalse(result.get("isError"), result)
                self.assertEqual(sum(posted_entity == entity for posted_entity, _body in self.fresh.posts), 1)

    def test_existing_invoice_header_and_rows_are_found_by_typed_order_reference(self):
        self.confirm()
        prior = self.fresh.seed(RECEIPT, Date="2026-11-30T12:00:00", Организация_Key=self.fresh.organ,
            Контрагент_Key=self.fresh.supplier, Заказ=self.source, Заказ_Type="StandardODATA." + ORDER)
        result = self.call("create_1c_document", self.args)
        self.assertTrue(result.get("isError"), result)
        self.assertIn("уже есть накладная", str(result))
        self.fresh.objects[RECEIPT].clear()
        self.fresh.seed(RECEIPT + "_Запасы", Ref_Key=prior, Заказ=self.source, Заказ_Type="StandardODATA." + ORDER)
        result = self.call("create_1c_document", self.args)
        self.assertTrue(result.get("isError"), result)
        self.assertIn("строки других накладных", str(result))
        self.assertFalse(self.fresh.posts)

    def test_order_changed_after_snapshot_blocks_first_post(self):
        self.confirm()
        original = writes._document_snapshot
        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            self.fresh.objects[ORDER][0]["Запасы"][0]["Количество"] = "3"
            return result
        with patch.object(writes, "_document_snapshot", side_effect=changed):
            result = self.call("create_1c_document", self.args)
        self.assertTrue(result.get("isError"), result)
        self.assertFalse(self.fresh.posts)
        self.assertFalse(OneCWriteFence.objects.exists())

    def test_uncertain_post_uses_original_links_when_source_changes(self):
        self.confirm()
        self.fresh.lose_response = True
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.assertEqual(len(self.fresh.posts), 1)
        self.fresh.objects[ORDER][0]["Запасы"][0]["Количество"] = "3"
        self.fresh.objects[ITEMS][0][ACCOUNT_FIELDS[0]] = EMPTY
        result = self.call("create_1c_document", self.args)
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(len(self.fresh.posts), 1)
        snapshot = OneCDraftRequest.objects.get(kind="document").document_snapshot
        self.assertEqual(snapshot["invoice_order_source"]["order_ref"], self.source)

    def test_wrong_readback_order_remains_blocked_without_reposting(self):
        self.confirm()
        self.fresh.lose_response = True
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.fresh.objects[RECEIPT][0]["Запасы"][0]["Заказ"] = str(uuid4())
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.assertTrue(OneCWriteFence.objects.exclude(pk__startswith="iol:").get().mismatch)
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.assertEqual(len(self.fresh.posts), 1)

    def test_interleaved_invoices_cannot_both_claim_one_automatic_order(self):
        self.confirm()
        other = {**self.args, "source_number": "SYNTH-OTHER-INVOICE"}
        original, interleaved = writes._claim, False
        def claim(*args, **kwargs):
            nonlocal interleaved
            if not interleaved:
                # The first request already passed both its GET checks. A second
                # request finishes before the first can claim its different key.
                interleaved = True
                result = self.call("create_1c_document", other)
                self.assertFalse(result.get("isError"), result)
            return original(*args, **kwargs)
        with patch.object(writes, "_claim", side_effect=claim):
            result = self.call("create_1c_document", self.args)
        self.assertTrue(result.get("isError"), result)
        self.assertIn("занята другим запросом", str(result))
        self.assertEqual(len(self.fresh.posts), 1)
        self.assertEqual(OneCWriteFence.objects.filter(pk__startswith="iol:").count(), 1)
        self.assertEqual(OneCWriteFence.objects.exclude(pk__startswith="iol:").count(), 1)

    def test_unresolved_invoice_retains_order_guard_and_explicit_choice_remains_available(self):
        self.confirm()
        self.fresh.drop_write = True
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.fresh.drop_write = False
        other = {**self.args, "source_number": "SYNTH-OTHER-INVOICE"}
        blocked = self.call("create_1c_document", other)
        self.assertTrue(blocked.get("isError"), blocked)
        self.assertIn("занята другим запросом", str(blocked))
        self.assertTrue(self.call("create_1c_document", self.args).get("isError"))
        self.assertEqual(len(self.fresh.posts), 1)
        self.assertEqual(OneCWriteFence.objects.filter(pk__startswith="iol:").count(), 1)
        # An independently reconciled, explicitly selected delivery is
        # outside automatic order selection and retains the normal invoice fence.
        explicit = deepcopy(other)
        explicit["fields"].update(Заказ=self.source, Заказ_Type="StandardODATA." + ORDER)
        result = self.call("create_1c_document", explicit)
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(len(self.fresh.posts), 2)
