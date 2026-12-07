import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

from django.test import TestCase, override_settings
from PIL import Image

from pool_service.onec_draft_models import OneCWriteFence
from pool_service.services import onec_write_requests as writes
from pool_service.services.onec_nomenclature_enrichment import CATEGORIES, FILES, EMPTY, FILE_FIELDS, CATEGORY_FIELDS
from pool_service.services.onec_write_connection import ITEMS, WriteError
from pool_service.services.onec_nomenclature_accounts import ACCOUNT_FIELDS
from . import test_onec_writes as base_tests
from .test_onec_writes import CAT, SCHEMA, FreshEndpoint, Response


class PhotoEndpoint(FreshEndpoint):
    def __init__(self):
        super().__init__()
        self.fail_once = None
        self.patch_count = 0
        self.before_patch = None

    def seed(self, entity, **data):
        if entity == ITEMS:
            data = {"ФайлКартинки_Key": EMPTY, "DataVersion": "AAAAAAAB", **data}
        if entity == CATEGORIES:
            data = {"СчетУчетаЗапасов_Key": "00000000-0000-0000-0000-000000000021",
                    "СчетУчетаЗатрат_Key": "00000000-0000-0000-0000-000000000090", **data}
        return super().seed(entity, **data)

    def open(self, req, timeout):
        uri = urlsplit(req.full_url)
        path = unquote(uri.path).split("/")[-1]
        method = req.get_method()
        if method == "PATCH":
            self.patch_count += 1
            key = path.split("guid'")[1].split("'")[0]
            card = next(r for r in self.objects[ITEMS] if r["Ref_Key"] == key)
            if self.before_patch:
                self.before_patch(card)
            if req.get_header("If-match") != card["DataVersion"]:
                raise HTTPError(req.full_url, 412, "stale", {}, None)
            self.assert_photo_body = json.loads(req.data)
            assert set(self.assert_photo_body) == {"ФайлКартинки_Key"}
            card.update(self.assert_photo_body, DataVersion="AAAAAAAC")
            if self.fail_once == "PATCH":
                self.fail_once = None
                raise URLError("lost")
            return Response(b"", 204)
        if method == "GET" and parse_qs(uri.query).get("$top") == ["101"]:
            return Response(json.dumps({"value": self.objects[path][:101]}).encode())
        result = super().open(req, timeout)
        if method == "POST" and self.fail_once == path:
            self.fail_once = None
            raise URLError("lost")
        return result


class NomenclatureEnrichmentTests(TestCase):
    enable = base_tests.OneCWriteTests.enable
    call = base_tests.OneCWriteTests.call
    prepare = base_tests.OneCWriteTests.prepare
    commit = base_tests.OneCWriteTests.commit

    def setUp(self):
        self.enable(patch.dict(SCHEMA, {
            CATEGORIES: {**CAT, **CATEGORY_FIELDS, "Code": "Edm.String", "Parent_Key": "Edm.Guid", **dict.fromkeys(ACCOUNT_FIELDS, "Edm.Guid")},
            FILES: {**CAT, **FILE_FIELDS},
            ITEMS: {**SCHEMA[ITEMS], "ФайлКартинки_Key": "Edm.Guid", "DataVersion": "Edm.String", "КатегорияНоменклатуры_Key": "Edm.Guid"},
        }))
        self.enable(patch("pool_service.tests.test_onec_writes.FreshEndpoint", PhotoEndpoint))
        base_tests.OneCWriteTests.setUp(self)
        raw = BytesIO()
        Image.new("RGB", (40, 30), "blue").save(raw, "PNG")
        self.download = self.enable_download(raw.getvalue())
        self.category = self.fresh.seed(CATEGORIES, Description="Насосы", IsFolder=False,
                                       ТипНоменклатурыПоУмолчанию="Запас", Parent_Key=EMPTY)

    def enable_download(self, raw):
        cm = patch("pool_service.avito_services_media._download", return_value=raw)
        result = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        return result

    def card(self, article="PHOTO-1", **extra):
        return {"name": "Тестовый насос", "unit": "шт", "article": article, "vat_category": "Общая",
                "category": "Насосы", "accounting_category": "Насосы", "photo_url": "https://images.example.test/pump.png", **extra}

    def test_existing_category_and_exact_photo_are_saved_and_verified_once(self):
        row, ticket = self.prepare("nomenclature", self.card())
        row.refresh_from_db()
        self.assertEqual(row.card_plan[0]["category"]["action"], "exists")
        self.assertEqual(self.download.call_count, 1)
        first = self.commit(ticket)["results"][0]
        self.assertEqual(first["photo_status"], "verified")
        self.assertEqual(self.fresh.objects[ITEMS][0]["КатегорияНоменклатуры_Key"], self.category)
        self.assertEqual(row.card_plan[0]["accounts"]["category_ref"], self.category)
        for field in ACCOUNT_FIELDS:
            self.assertEqual(self.fresh.objects[ITEMS][0][field], row.card_plan[0]["accounts"]["values"][field])
        file = self.fresh.objects[FILES][0]
        self.assertEqual(file["ВладелецФайла_Key"], first["ref_key"])
        self.assertEqual(file["ФайлХранилище_Type"], "application/octet-stream")
        self.assertEqual(self.fresh.objects[ITEMS][0]["ФайлКартинки_Key"], file["Ref_Key"])
        second = self.commit(ticket)["results"][0]
        self.assertEqual(second["photo_status"], "verified")
        self.assertEqual(len(self.fresh.posts), 2)
        self.assertEqual(self.fresh.patch_count, 1)
        self.assertEqual(self.download.call_count, 1)

    def test_new_category_is_in_approval_and_is_shared_by_two_cards(self):
        row, ticket = self.prepare("nomenclature", {"items": [self.card("P-1", category="Фильтры"), self.card("P-2", category="Фильтры")]})
        row.refresh_from_db()
        self.assertEqual(len(row.card_plan), 2)
        self.assertTrue(all(c["category"]["action"] == "create" for c in row.card_plan))
        with override_settings(ONEC_MCP_WRITE_HOURLY_LIMIT=2):
            result = self.commit(ticket)
        self.assertEqual([r["photo_status"] for r in result["results"]], ["verified", "verified"])
        self.assertEqual(len([r for r in self.fresh.objects[CATEGORIES] if r["Description"] == "Фильтры"]), 1)
        category = next(r for r in self.fresh.objects[CATEGORIES] if r["Description"] == "Фильтры")
        for field in ACCOUNT_FIELDS:
            self.assertEqual(category[field], row.card_plan[0]["accounts"]["values"][field])
        self.assertEqual(len(self.fresh.objects[FILES]), 2)
        self.assertEqual(OneCWriteFence.objects.exclude(pk__startswith="ncl:").count(), 2)

    def test_lost_category_post_reconciles_without_second_post(self):
        _, ticket = self.prepare("nomenclature", self.card(category="Фильтры"))
        self.fresh.fail_once = CATEGORIES
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.assertFalse(self.fresh.objects[ITEMS])
        self.assertEqual(self.commit(ticket)["results"][0]["photo_status"], "verified")
        self.assertEqual(sum(p == CATEGORIES for p, _ in self.fresh.posts), 1)

    def test_lost_photo_post_returns_created_item_and_resumes_same_file(self):
        _, ticket = self.prepare("nomenclature", self.card())
        self.fresh.fail_once = FILES
        first = self.commit(ticket)["results"][0]
        self.assertEqual(first["status"], "unconfirmed")
        self.assertIn("ref_key", first["created_item"])
        self.assertEqual(self.commit(ticket)["results"][0]["photo_status"], "verified")
        self.assertEqual(len(self.fresh.posts), 2)

    def test_lost_patch_reconciles_without_repeating_mutation(self):
        _, ticket = self.prepare("nomenclature", self.card())
        self.fresh.fail_once = "PATCH"
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.assertEqual(self.commit(ticket)["results"][0]["photo_status"], "verified")
        self.assertEqual(self.fresh.patch_count, 1)

    def test_concurrent_staff_photo_is_not_overwritten(self):
        _, ticket = self.prepare("nomenclature", self.card())
        staff_photo = str(uuid4())
        self.fresh.before_patch = lambda card: card.update(DataVersion="AAAAAAAD", ФайлКартинки_Key=staff_photo)
        first = self.commit(ticket)["results"][0]
        self.assertEqual(first["status"], "unconfirmed")
        self.assertEqual(self.fresh.objects[ITEMS][0]["ФайлКартинки_Key"], staff_photo)
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.assertEqual(self.fresh.patch_count, 1)

    def test_photo_changed_after_approval_blocks_every_write(self):
        row, ticket = self.prepare("nomenclature", self.card(category="Фильтры"))
        row.refresh_from_db()
        row.document_snapshot["nomenclature_photos"]["photo-1"]["base64"] = "dGFtcGVyZWQ="
        row.save(update_fields=["document_snapshot"])
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.assertFalse(self.fresh.posts)

    def test_empty_account_source_blocks_preparation_and_changed_source_blocks_write(self):
        row, ticket = self.prepare("nomenclature", self.card(category="Фильтры"))
        self.fresh.objects[CATEGORIES][0][ACCOUNT_FIELDS[0]] = EMPTY
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.assertFalse(self.fresh.posts)
        with self.assertRaises(WriteError):
            writes.review_plan(row, {})

    def test_new_category_requires_existing_accounting_source(self):
        card = self.card(category="Новая категория без учёта")
        card.pop("accounting_category")
        row, _ticket = self.prepare("nomenclature", card, approve=False)
        with self.assertRaises(WriteError):
            writes.review_plan(row, {})
        self.assertFalse(self.fresh.posts)

    def test_account_mismatch_after_lost_item_post_is_sticky(self):
        _row, ticket = self.prepare("nomenclature", self.card())
        self.fresh.fail_once = ITEMS
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.fresh.objects[ITEMS][0][ACCOUNT_FIELDS[0]] = EMPTY
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.assertTrue(OneCWriteFence.objects.exclude(pk__startswith="ncl:").get().mismatch)
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.assertEqual(sum(entity == ITEMS for entity, _body in self.fresh.posts), 1)

    def test_changed_category_or_missing_photo_schema_blocks_creation(self):
        row, ticket = self.prepare("nomenclature", self.card())
        self.fresh.objects[CATEGORIES][0]["ТипНоменклатурыПоУмолчанию"] = "Услуга"
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.assertFalse(self.fresh.posts)
        self.fresh.objects[CATEGORIES][0]["ТипНоменклатурыПоУмолчанию"] = "Запас"
        with patch.dict(SCHEMA, {FILES: CAT}):
            self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.assertFalse(self.fresh.posts)

    def test_existing_item_is_never_changed_or_given_an_attachment(self):
        self.fresh.seed(ITEMS, Артикул="PHOTO-1", Code="EXISTS", IsFolder=False)
        _, ticket = self.prepare("nomenclature", self.card(category="Фильтры"))
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "exists")
        self.assertFalse(self.fresh.posts)
        self.assertFalse(self.download.called)

    def test_item_appearing_after_approval_is_not_enriched(self):
        _, ticket = self.prepare("nomenclature", self.card(category="Фильтры"))
        self.fresh.seed(ITEMS, Артикул="PHOTO-1", Code="EXISTS", IsFolder=False)
        result = self.commit(ticket)["results"][0]
        self.assertEqual(result["enrichment_status"], "existing_item_unchanged")
        self.assertFalse(self.fresh.posts)

    def test_public_photo_policy_rejects_non_https_and_private_addresses(self):
        from pool_service.services.onec_draft_intent import nomenclature_intent
        for url in ("http://images.example/p.png", "https://127.0.0.1/a", "https://user:pass@images.example/a", "file:///x"):
            with self.subTest(url=url), self.assertRaises(WriteError):
                nomenclature_intent(self.card(photo_url=url))
        self.assertFalse(self.download.called)

    def test_invalid_photo_is_rejected_before_any_1c_write(self):
        self.download.return_value = b"not an image"
        row, _ticket = self.prepare("nomenclature", self.card(), approve=False)
        with self.assertRaises(WriteError):
            writes.review_plan(row, {})
        self.assertFalse(self.fresh.posts)

    def test_unknown_auxiliary_post_without_object_is_not_replayed(self):
        _, ticket = self.prepare("nomenclature", self.card(category="Фильтры"))
        self.fresh.drop_write = True
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.fresh.drop_write = False
        self.assertEqual(self.commit(ticket)["results"][0]["status"], "unconfirmed")
        self.assertEqual(len(self.fresh.posts), 1)

    def test_review_renders_frozen_photo_and_new_category(self):
        from django.urls import reverse
        row, _ticket = self.prepare("nomenclature", self.card(category="Фильтры"), approve=False)
        response = self.client.get(reverse("onec_drafts_detail", args=[row.pk]))
        self.assertContains(response, "создать новую")
        self.assertContains(response, "data:image/jpeg;base64,")
        self.assertContains(response, "Фильтры")

    def test_concurrent_auxiliary_mismatch_cannot_be_used_for_item_creation(self):
        from pool_service.services.onec_write_connection import FreshWriter
        _, ticket = self.prepare("nomenclature", self.card(category="Фильтры"))
        original = FreshWriter.active
        def active(writer, entity, fields, where, **kwargs):
            result = original(writer, entity, fields, where, **kwargs)
            if entity == CATEGORIES and where.startswith("Ref_Key") and result:
                OneCWriteFence.objects.filter(pk__startswith="ncl:", verified_at__isnull=True).update(mismatch=True)
            return result
        with patch.object(FreshWriter, "active", active):
            result = self.commit(ticket)["results"][0]
        self.assertEqual(result["status"], "unconfirmed")
        self.assertFalse(self.fresh.objects[ITEMS])

    def test_item_appearing_at_final_lookup_is_not_reported_with_our_category(self):
        from pool_service.services.onec_write_connection import FreshWriter
        _, ticket = self.prepare("nomenclature", self.card())
        original = FreshWriter.item
        count = 0
        def item(writer, article, **kwargs):
            nonlocal count
            count += 1
            if count == 2:
                self.fresh.seed(ITEMS, Артикул=article, Code="STAFF", IsFolder=False)
            return original(writer, article, **kwargs)
        with patch.object(FreshWriter, "item", item):
            result = self.commit(ticket)["results"][0]
        self.assertEqual(result["enrichment_status"], "existing_item_unchanged")
        self.assertNotIn("category", result)
        self.assertFalse(self.fresh.posts)
