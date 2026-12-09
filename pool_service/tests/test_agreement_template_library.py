from datetime import date
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from docx import Document

from pool_service.agreement_catalog import defaults_for
from pool_service.client_crm_models import ClientOwnedObject
from pool_service.customer_agreement_models import AgreementTemplate, AgreementTemplateRevision, CustomerAgreementDraft
from pool_service.customer_agreement_profiles import AgreementCustomerProfile, AgreementVatPolicy
from pool_service.models import Client, Organization, OrganizationAccess


def sample(purpose, body):
    document = Document()
    p = document.add_paragraph()
    p.add_run("Заказчик {{cus").bold = True
    p.add_run("tomer}}")
    document.add_paragraph(body)
    document.add_paragraph("Период {{start}} — {{end}}. {{months}}" if purpose == "maintenance" else "{{subject}}")
    cell = document.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = "Итого {{total}}. {{vat}}"
    data = BytesIO()
    document.save(data)
    return SimpleUploadedFile("template.docx", data.getvalue())


class TemplateLibraryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name="Тестовая организация")
        cls.other = Organization.objects.create(name="Вторая организация")
        cls.owner = get_user_model().objects.create_user("template-owner")
        cls.foreign = get_user_model().objects.create_user("template-external")
        OrganizationAccess.objects.create(user=cls.owner, organization=cls.org, role="owner")
        OrganizationAccess.objects.create(user=cls.foreign, organization=cls.other, role="owner")
        cls.school = Client.objects.create(organization=cls.org, name="МАДОУ «Пример»", client_type="legal")
        ClientOwnedObject.objects.create(client=cls.school, object_type="pool", address="Тестовый объект")
        AgreementCustomerProfile.objects.create(counterparty=cls.school, procurement_basis="пункт из карточки",
                                               extra_details="ОКПО: пример", updated_by=cls.owner)
        AgreementVatPolicy.objects.create(organization=cls.org, valid_from=date(2027, 1, 11),
                                          valid_until=date(2027, 12, 31), mode="exempt", reference="тест", created_by=cls.owner)

    def setUp(self):
        self.client.force_login(self.owner)

    def url(self, name, *args, org=None):
        return reverse(name, args=args) + f"?org_id={(org or self.org).pk}"

    def upload(self, name, purpose, body, *, template=None, common=True, previous=0):
        url = self.url("agreement_template_edit", template.pk) if template else self.url("agreement_template_catalog")
        return self.client.post(url, {"name": name, "purpose": purpose, "document": sample(purpose, body),
                                      "previous": previous, "for_madou": "on" if common else ""})

    def test_defaults_by_purpose_and_client(self):
        for kind in ("maintenance", "goods", "services"):
            self.assertEqual(self.upload(kind, kind, "Основная версия").status_code, 302)
        options = dict(AgreementTemplate.objects.values_list("purpose", "pk"))
        school = Client.objects.create(organization=self.org, name="Муниципальное автономное дошкольное образовательное учреждение «Ручей»")
        self.assertEqual({k: v[0].pk for k, v in defaults_for(school).items()}, options)
        self.assertFalse(defaults_for(Client.objects.create(organization=self.org, name="МБДОУ «Пример»")))
        self.assertEqual(self.upload("Особые товары", "goods", "Другие условия", common=False).status_code, 302)
        chosen = AgreementTemplate.objects.get(name="Особые товары")
        self.assertEqual(self.client.post(self.url("agreement_client_defaults", school.pk), {"goods": chosen.pk}).status_code, 302)
        self.assertEqual(defaults_for(school)["goods"][0], chosen)
        self.assertEqual(defaults_for(self.school)["goods"][0].pk, options["goods"])
        wrong = self.client.post(self.url("agreement_client_defaults", school.pk), {"maintenance": chosen.pk})
        self.assertTrue(wrong.context["form"].has_error("maintenance"))
        card = self.client.get(reverse("client_detail", args=[school.pk]))
        self.assertContains(card, "Особые товары")
        self.assertContains(card, "Создать договор")

    def test_private_preview_print_word_and_revision_pin(self):
        self.upload("Обслуживание", "maintenance", "Редакция А. {{procurement_basis}}. {{customer_details}}")
        item = AgreementTemplate.objects.get()
        url = self.url("customer_agreement_create")
        response = self.client.post(url, {"action": "preview", "template": "auto", "counterparty": self.school.pk,
                                          "purpose": "maintenance", "year": 2027, "months": [10, 2, 1, 2],
                                          "monthly": "10600.25", "grouping": "one", "first_date": "2027-01-11"})
        for value in ("январь, февраль и октябрь 2027 года", "31 800,75", "11.01.2027", "Без НДС.",
                      "пункт из карточки", "ОКПО: пример", "Редакция А"):
            self.assertContains(response, value)
        token = response.context["preview_token"]
        self.assertEqual(self.upload(item.name, item.purpose, "Редакция Б", template=item, previous=1).status_code, 302)
        stale = self.upload(item.name, item.purpose, "Редакция В", template=item, previous=1)
        self.assertContains(stale, "Появилась новая версия")
        self.assertEqual(item.revisions.count(), 2)
        self.assertContains(self.client.post(url, {"action": "print", "preview_token": token}), "Редакция А")
        for _ in range(2):
            self.assertEqual(self.client.post(url, {"action": "save", "preview_token": token}).status_code, 302)
        draft = CustomerAgreementDraft.objects.get()
        self.assertEqual(draft.template_revision.number, 1)
        word = self.client.get(self.url("customer_agreement_word", draft.pk))
        output = Document(BytesIO(b"".join(word.streaming_content)))
        self.assertEqual(output.tables[0].cell(0, 0).text, "Итого 31 800,75. Без НДС.")
        self.assertIn("Заказчик МАДОУ «Пример»", [p.text for p in output.paragraphs])
        self.assertTrue(any("Редакция А" in p.text for p in output.paragraphs))

    def test_create_from_customer_card_requires_an_address_when_multiple_pools_exist(self):
        ClientOwnedObject.objects.create(client=self.school, object_type="pool", address="Второй объект")
        self.upload("Обслуживание", "maintenance", "Адрес: {{object_address}}")
        url = self.url("customer_agreement_create")
        page = self.client.get(f"{url}&client_id={self.school.pk}")
        address = page.context["form"]["object_address"]
        self.assertFalse(address.value())
        self.assertEqual(list(address.field.widget.choices)[0], ("", "Выберите адрес"))
        response = self.client.post(url, {
            "action": "preview", "template": "auto", "counterparty": self.school.pk,
            "year": 2027, "months": [1], "monthly": "100", "grouping": "one",
        })
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.context["form"].has_error("object_address"))
        self.assertFalse(response.context["preview_token"])

    def test_goods_and_additional_services_without_pool_or_monthly_rate(self):
        school = Client.objects.create(organization=self.org, name="МАДОУ «Другой»")
        for kind in ("goods", "services"):
            self.upload(kind, kind, kind)
            replay = self.client.post(self.url("customer_agreement_create"), {
                "action": "preview", "purpose": kind, "template": "auto", "counterparty": school.pk,
                "description": "Согласованная позиция", "price": "2900.50", "from_date": "2027-02-01", "to_date": "2027-02-25",
            })
            self.assertContains(replay, "Согласованная позиция")
            self.assertContains(replay, "2 900,50")
            doc = replay.context["previews"][0]
            self.assertEqual(doc["purpose"], kind)
            self.assertEqual(doc["months"], [])

    def test_payment_fallback_yields_to_confirmed_customer_terms(self):
        self.upload("Оплата", "maintenance", "Источник: {{funding|по образцу}}. Срок: {{payment|по образцу}}.")
        data = {"action": "preview", "template": "auto", "counterparty": self.school.pk,
                "year": 2027, "months": [3], "monthly": "100", "grouping": "one"}
        url = self.url("customer_agreement_create")
        self.assertContains(self.client.post(url, data), "Источник: по образцу. Срок: по образцу.")
        AgreementCustomerProfile.objects.filter(counterparty=self.school).update(
            payment_funding="средств учреждения", payment_rule="custom", payment_days=3,
            receipt_channel="act", payment_reference="тестовое основание")
        self.assertContains(self.client.post(url, data), "Источник: средств учреждения. Срок: 3 рабочих дня")

    def test_repeated_long_fields_show_error_before_saving(self):
        self.upload("Поставка", "goods", "{{subject}} " * 35)
        response = self.client.post(self.url("customer_agreement_create"), {
            "action": "preview", "purpose": "goods", "template": "auto", "counterparty": self.school.pk,
            "description": "т" * 3900, "price": "120", "from_date": "2027-01-01", "to_date": "2027-01-31",
        })
        self.assertContains(response, "Слишком большой результат подстановок", status_code=400)
        self.assertFalse(response.context["preview_token"])
        self.assertFalse(CustomerAgreementDraft.objects.exists())

    def test_cross_organization_and_invalid_upload(self):
        self.upload("Частный", "maintenance", "Только первая организация")
        item = AgreementTemplate.objects.get()
        revision = item.revisions.get()
        self.client.force_login(self.foreign)
        self.assertEqual(self.client.get(self.url("agreement_template_source", revision.pk, org=self.other)).status_code, 404)
        self.assertEqual(self.client.get(self.url("agreement_template_source", revision.pk)).status_code, 403)
        self.assertEqual(self.client.get(self.url("agreement_client_defaults", self.school.pk, org=self.other)).status_code, 404)
        self.client.force_login(self.owner)
        self.assertTrue(self.upload("Ошибка", "maintenance", "{{unknown}}").context["form"].has_error("document"))
        self.assertEqual(AgreementTemplateRevision.objects.count(), 1)
