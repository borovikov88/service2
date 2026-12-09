from datetime import date
from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from docx import Document

from pool_service.customer_agreement_models import CustomerAgreementDraft
from pool_service.customer_agreement_profiles import AgreementIssuer, AgreementSupplierProfile, AgreementVatPolicy
from pool_service.customer_agreement_forms import TEMPLATE
from pool_service.client_crm_models import ClientOwnedObject
from pool_service.crm_commercial_models import CrmAccess
from pool_service.models import Client, Organization, OrganizationAccess
from pool_service.client_crm_models import ClientCRMProfile



class CustomerAgreementsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user("test-agreement-owner")
        cls.outside = get_user_model().objects.create_user("test-agreement-outsider")
        cls.manager = get_user_model().objects.create_user("test-agreement-manager")
        cls.org = Organization.objects.create(name="Тестовый исполнитель", crm_v2_read=True, crm_v2_write=True)
        cls.other = Organization.objects.create(name="Другая организация")
        OrganizationAccess.objects.create(user=cls.owner, organization=cls.org, role="owner")
        OrganizationAccess.objects.create(user=cls.outside, organization=cls.other, role="owner")
        OrganizationAccess.objects.create(user=cls.manager, organization=cls.org, role="manager")
        CrmAccess.objects.create(user=cls.manager, organization=cls.org, edit_own_deals=True)
        cls.customer = Client.objects.create(organization=cls.org, name="Тестовое учреждение", client_type="legal")
        ClientCRMProfile.objects.create(client=cls.customer, responsible=cls.manager)
        ClientOwnedObject.objects.create(client=cls.customer, object_type="pool", address="Проверочный адрес")
        cls.unassigned = Client.objects.create(organization=cls.org, name="Тестовый без назначения")
        cls.foreign = Client.objects.create(organization=cls.other, name="Чужой тестовый клиент")

    def setUp(self):
        self.client.force_login(self.owner)
        self.url = reverse("customer_agreements") + f"?org_id={self.org.pk}"
        self.create_url = reverse("customer_agreement_create") + f"?org_id={self.org.pk}"

    def form(self, **kwargs):
        return dict(action="preview", counterparty=self.customer.pk, template=TEMPLATE,
                    year=2027, monthly="11000.25", months=[1, 2, 3, 4, 10, 11, 12], grouping="periods",
                    object_address="Проверочный адрес", acceptance="По акту", payment="По договору", **kwargs)

    def test_contract_navigation_matches_access_without_development_entry(self):
        overview = self.client.get(reverse("crm_index") + f"?org_id={self.org.pk}")
        self.assertEqual(overview.status_code, 200)
        for css in ("desktop-sidebar__sublink", "ui-dropdown__item", "mobile-submenu__item"):
            self.assertContains(overview, f'href="{self.url}" class="{css}')
        self.assertNotContains(overview, f'href="{reverse("development_task_list")}"')
        self.assertNotContains(overview, "Разработка")

        OrganizationAccess.objects.filter(user=self.manager, organization=self.org).update(role="service")
        self.client.force_login(self.manager)
        overview = self.client.get(reverse("crm_index") + f"?org_id={self.org.pk}")
        self.assertEqual(overview.status_code, 200)
        self.assertNotContains(overview, self.url)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_registry_and_creation_are_separate(self):
        registry = self.client.get(self.url)
        self.assertContains(registry, self.create_url)
        self.assertContains(registry, 'target="_blank" rel="noopener"')
        self.assertContains(registry, "Применить фильтры")
        self.assertNotContains(registry, "counterparty-search")
        creation = self.client.get(self.create_url)
        self.assertContains(creation, "Новый договор")
        self.assertContains(creation, "counterparty-search")
        self.assertNotContains(creation, "agreement-list")
        self.assertEqual(CustomerAgreementDraft.objects.count(), 0)
        self.client.force_login(self.outside)
        self.assertEqual(self.client.get(self.create_url).status_code, 403)

    def test_registry_filters_keep_scope_and_preview_links(self):
        for year in (2027, 2028):
            form = self.form()
            form.update(year=year, months=[1])
            token = self.client.post(self.create_url, form).context["preview_token"]
            self.client.post(self.create_url, {"action": "save", "preview_token": token})
        draft = CustomerAgreementDraft.objects.get(snapshot__year=2027)
        response = self.client.get(reverse("customer_agreements"), {"year": 2027, "q": "Тестовое", "org_id": self.org.pk})
        self.assertEqual(list(response.context["page"]), [draft])
        self.assertContains(response, 'year=2027')
        self.assertContains(response, 'q=%D0%A2')
        result = self.client.get(self.url + f"&year=2027&selected={draft.pk}")
        self.assertEqual(result.context["selected"], draft)
        self.assertContains(result, "Скачать Word")
        self.assertEqual(self.client.get(self.url + f"&year=2028&selected={draft.pk}").status_code, 404)
        self.assertContains(self.client.get(self.url + "&created_from=2099-01-01"), "договоры не найдены")
        self.assertContains(self.client.get(self.url + "&created_from=2027-02-01&created_to=2027-01-01"),
                            "Конец периода не может быть раньше начала")
        self.client.force_login(self.manager)
        self.assertEqual(list(self.client.get(self.url + "&year=2027").context["page"]), [])

    def test_preview_print_save_and_word(self):
        form = self.form()
        preview = self.client.post(self.create_url, form)
        self.assertEqual(preview.status_code, 200)
        docs = preview.context["previews"]
        self.assertEqual([doc["total"] for doc in docs], ["44001.00", "33000.75"])
        self.assertEqual([doc["start"] for doc in docs], ["01.01.2027", "01.10.2027"])
        self.assertEqual([doc["end"] for doc in docs], ["30.04.2027", "31.12.2027"])
        self.assertContains(preview, "включая все необходимые химические реагенты", count=2)
        token = preview.context["preview_token"]
        printed = self.client.post(self.create_url, {"action": "print", "preview_token": token})
        self.assertContains(printed, "ЧЕРНОВИК · НЕ ПОДПИСАН", count=2)
        self.assertContains(printed, "Сохранить как PDF")
        self.assertEqual(CustomerAgreementDraft.objects.count(), 0)
        first = self.client.post(self.create_url, {"action": "save", "preview_token": token})
        repeated = self.client.post(self.create_url, {"action": "save", "preview_token": token})
        self.assertEqual(first.url, repeated.url)
        self.assertEqual(CustomerAgreementDraft.objects.count(), 2)
        drafts = list(CustomerAgreementDraft.objects.order_by("part"))
        Client.objects.filter(pk=self.customer.pk).update(name="Переименованный")
        selected = self.client.get(first.url)
        self.assertIn("no-store", selected.headers["Cache-Control"])
        self.assertContains(selected, "Тестовое учреждение")
        word = self.client.get(reverse("customer_agreement_word", args=[drafts[0].pk]) + f"?org_id={self.org.pk}")
        result = Document(BytesIO(b"".join(word.streaming_content)))
        rendered = [paragraph.text for paragraph in result.paragraphs]
        self.assertEqual([line for line in rendered[3:] if not line.startswith("Сумма, ₽:")], [clause["text"] for clause in docs[0]["paragraphs"]])
        self.assertEqual(rendered[2], docs[0]["draft_notice"])
        self.assertIn("Сумма, ₽: 44001.00", rendered)
        for fragment in ("ПРАВА И ОБЯЗАННОСТИ", "ОТВЕТСТВЕННОСТЬ СТОРОН", "ЗАКЛЮЧИТЕЛЬНЫЕ ПОЛОЖЕНИЯ",
                         "АДРЕСА, БАНКОВСКИЕ РЕКВИЗИТЫ", "в семидневный срок"):
            self.assertContains(preview, fragment, count=2)
            self.assertContains(printed, fragment, count=2)
        self.assertContains(printed, "одиннадцать тысяч рублей, 25 коп.", count=2)
        self.assertNotContains(printed, "Подменённый перечень")

    def test_arbitrary_months_full_year_and_manual_validation(self):
        data = self.form()
        data.update(months=[1, 3, 4, 5, 6, 8, 11, 12], grouping="one")
        docs = self.client.post(self.url, data).context["previews"]
        self.assertEqual(len(docs), 1)
        self.assertEqual(len(docs[0]["months"]), 8)
        self.assertNotIn("Февраль", docs[0]["months"])
        data.update(months=list(range(1, 13)), grouping="periods")
        self.assertEqual(self.client.post(self.url, data).context["previews"][0]["total"], "132003.00")
        data.update(months=[1, 2, 3, 4], grouping="manual", split_before=[3])
        self.assertEqual([len(d["months"]) for d in self.client.post(self.url, data).context["previews"]], [2, 2])
        data["split_before"] = [5]
        self.assertEqual(self.client.post(self.url, data).status_code, 400)

    def test_no_access_to_foreign_client_or_draft_or_preview_token(self):
        form = self.form()
        form["counterparty"] = self.foreign.pk
        self.assertEqual(self.client.post(self.url, form).status_code, 403)
        preview = self.client.post(self.url, self.form())
        token = preview.context["preview_token"]
        self.assertEqual(self.client.post(self.url, {"action": "save", "preview_token": token + "!"}).status_code, 409)
        self.client.post(self.url, {"action": "save", "preview_token": token})
        draft = CustomerAgreementDraft.objects.first()
        self.client.force_login(self.outside)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(reverse("customer_agreements"), {"action": "print", "preview_token": token}).status_code, 403)
        for name in ("customer_agreement_print", "customer_agreement_word"):
            self.assertEqual(self.client.get(reverse(name, args=[draft.pk])).status_code, 404)

    def test_manager_only_own_assigned_customers_and_drafts(self):
        preview = self.client.post(self.url, self.form())
        self.client.post(self.url, {"action": "save", "preview_token": preview.context["preview_token"]})
        draft = CustomerAgreementDraft.objects.first()
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(self.url + f"&selected={draft.pk}").status_code, 404)
        form = self.form()
        form["counterparty"] = self.unassigned.pk
        self.assertEqual(self.client.post(self.url, form).status_code, 403)
        self.assertEqual(self.client.post(self.url, self.form()).status_code, 200)
        endpoint = reverse("customer_agreement_counterparties") + f"?org_id={self.org.pk}&q=Тест"
        found = self.client.get(endpoint).json()["items"]
        self.assertEqual([item["id"] for item in found], [self.customer.pk])

    def test_select_issuer_without_changing_client_scope_or_existing_snapshot(self):
        profile_values = dict(organization=self.org, updated_by=self.owner)
        alternate = AgreementIssuer.objects.create(
            **profile_values, name="Исполнитель Б", legal_name="Тестовое ООО Б", inn="1000000002",
            kpp="100000002", ogrn="1000000000002", legal_address="Юридический адрес Б",
            settlement_account="10000000000000000002", bank_name="Банк Б", signatory="директора Тестова (устав)",
        )
        individual = AgreementIssuer.objects.create(
            **profile_values, name="Исполнитель В", legal_name="Индивидуальный предприниматель Тестов",
            inn="100000000003", ogrn="100000000000003", is_entrepreneur=True,
            legal_address="Адрес ИП", signatory="Тестов И. И.",
        )
        common = dict(
            organization=self.org, valid_from=date(2027, 1, 1), valid_until=date(2027, 12, 31),
            created_by=self.owner, reference="Тестовое основание",
        )
        AgreementVatPolicy.objects.create(**common, mode="exempt")
        AgreementVatPolicy.objects.create(**common, issuer=alternate, mode="included", rate=Decimal("22"))
        page = self.client.get(self.create_url)
        self.assertContains(page, 'Исполнитель Б')
        self.assertContains(page, 'Исполнитель В')
        self.assertNotContains(page, "10000000000000000002")
        AgreementSupplierProfile.objects.create(
            organization=self.org, updated_by=self.owner, inn="1000000001", legal_address="Адрес по реквизитам",
        )
        base = self.client.post(self.create_url, self.form()).context["previews"][0]
        self.assertEqual(base["supplier"], "Тестовый исполнитель")
        self.assertEqual(base["vat"], "Без НДС.")
        self.assertEqual(base["supplier_inn"], "1000000001")
        self.assertIn("Адрес: Адрес по реквизитам", [x["text"] for x in base["paragraphs"]])
        chosen = self.client.post(self.create_url, self.form(issuer=alternate.pk))
        self.assertContains(chosen, "Юридический адрес Б")
        self.assertContains(chosen, "Проверочный адрес")
        self.assertContains(chosen, "10000000000000000002")
        self.assertContains(chosen, "НДС 22 %")
        self.assertContains(chosen, "директора Тестова")
        self.assertNotContains(chosen, "Адрес ИП")
        self.assertEqual(CustomerAgreementDraft.objects.count(), 0)
        self.client.post(self.create_url, {"action": "save", "preview_token": chosen.context["preview_token"]})
        draft = CustomerAgreementDraft.objects.order_by("pk").first()
        self.assertEqual(draft.organization, self.org)
        self.assertEqual(draft.counterparty, self.customer)
        self.assertEqual(draft.snapshot["issuer_id"], alternate.pk)
        AgreementIssuer.objects.filter(pk=alternate.pk).update(legal_address="Новый адрес Б")
        word = self.client.get(reverse("customer_agreement_word", args=[draft.pk]) + f"?org_id={self.org.pk}")
        rendered = [paragraph.text for paragraph in Document(BytesIO(b"".join(word.streaming_content))).paragraphs]
        self.assertIn("Адрес: Юридический адрес Б", rendered)
        self.assertNotIn("Адрес: Новый адрес Б", rendered)

        chosen = self.client.post(self.create_url, self.form(issuer=individual.pk))
        doc = chosen.context["previews"][0]
        self.assertEqual(doc["vat"], "")
        self.assertIn("именуемый", doc["paragraphs"][1]["text"])
        self.assertIn("ОГРНИП 100000000000003", [x["text"] for x in doc["paragraphs"]])
        self.assertEqual(sum(p["text"].startswith("КПП ") for p in doc["paragraphs"]), 1)

    def test_only_owner_can_manage_issuers_and_foreign_or_inactive_ids_are_rejected(self):
        foreign = AgreementIssuer.objects.create(
            organization=self.other, name="Другой исполнитель", inn="1000000004", updated_by=self.outside,
        )
        route = reverse("customer_agreement_supplier_profile") + f"?org_id={self.org.pk}"
        new_url = route + "&issuer=new"
        data = {"action": "profile", "name": "Исполнитель А", "legal_name": "Тестовое ООО А",
                "inn": "1000000005", "legal_address": "Юридический адрес А", "is_active": "on"}
        self.assertContains(self.client.get(new_url), "Добавить исполнителя")
        result = self.client.post(new_url, data)
        self.assertEqual(result.status_code, 302)
        created = AgreementIssuer.objects.get(organization=self.org)
        self.assertEqual(created.updated_by, self.owner)
        self.assertEqual(self.client.post(new_url, data).status_code, 200)
        self.assertEqual(AgreementIssuer.objects.filter(organization=self.org).count(), 1)
        self.assertEqual(self.client.get(route + f"&issuer={foreign.pk}").status_code, 404)
        self.assertEqual(self.client.post(self.create_url, self.form(issuer=foreign.pk)).status_code, 400)
        self.assertEqual(self.client.post(self.create_url, self.form(issuer=[created.pk, foreign.pk])).status_code, 400)
        preview = self.client.post(self.create_url, self.form(issuer=created.pk))
        self.assertEqual(preview.status_code, 200)
        AgreementIssuer.objects.filter(pk=created.pk).update(is_active=False)
        self.assertNotContains(self.client.get(self.create_url), "Исполнитель А")
        self.assertEqual(self.client.post(self.create_url, self.form(issuer=created.pk)).status_code, 400)
        self.assertEqual(self.client.post(self.create_url, {"action": "save", "preview_token": preview.context["preview_token"]}).status_code, 409)
        self.assertEqual(CustomerAgreementDraft.objects.count(), 0)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(new_url).status_code, 403)
        self.assertEqual(self.client.post(new_url, data).status_code, 403)
        self.assertEqual(self.client.get(route + f"&issuer={created.pk}").status_code, 403)

    def test_committing_issuer_vat_policy_does_not_change_default_and_checks_overlap(self):
        issuer = AgreementIssuer.objects.create(
            organization=self.org, name="Исполнитель Б", inn="1000000002", updated_by=self.owner,
        )
        route = reverse("customer_agreement_supplier_profile") + f"?org_id={self.org.pk}"
        vat = {"action": "vat", "valid_from": "2027-01-01", "valid_until": "2027-12-31",
               "mode": "exempt", "reference": "Тестовое подтверждение"}
        self.assertEqual(self.client.post(route, vat).status_code, 302)
        self.assertEqual(self.client.post(route + f"&issuer={issuer.pk}", vat).status_code, 302)
        self.assertContains(self.client.post(route + f"&issuer={issuer.pk}", vat), "пересекающиеся даты")
        self.assertEqual(AgreementVatPolicy.objects.filter(organization=self.org, issuer__isnull=True).count(), 1)
        self.assertEqual(AgreementVatPolicy.objects.filter(organization=self.org, issuer=issuer).count(), 1)
