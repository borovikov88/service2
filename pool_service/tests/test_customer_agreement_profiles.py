from datetime import date
from decimal import Decimal
from io import BytesIO

from docx import Document
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from pool_service.client_crm_models import ClientOwnedObject
from pool_service.customer_agreement_defaults import vat_for_periods
from pool_service.customer_agreement_forms import TEMPLATE
from pool_service.customer_agreement_profiles import AgreementCustomerProfile, AgreementSupplierProfile, AgreementVatPolicy
from pool_service.models import Client, Organization, OrganizationAccess


class AgreementProfileDefaultsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.actor = get_user_model().objects.create_user("test-agreement-profile-owner")
        cls.other = get_user_model().objects.create_user("test-agreement-profile-external-owner")
        cls.org = Organization.objects.create(name="Синтетический исполнитель")
        cls.other_org = Organization.objects.create(name="Вторая организация")
        OrganizationAccess.objects.create(user=cls.actor, organization=cls.org, role="owner")
        OrganizationAccess.objects.create(user=cls.other, organization=cls.other_org, role="owner")
        cls.customer = Client.objects.create(organization=cls.org, name="Синтетический сад")
        ClientOwnedObject.objects.create(client=cls.customer, object_type="pool", address="Тестовый адрес объекта")
        ClientOwnedObject.objects.create(client=cls.customer, object_type="water", address="Другой тип объекта")
        cls.scope = f"?org_id={cls.org.pk}"

    def setUp(self):
        self.client.force_login(self.actor)

    def form(self, **overrides):
        return dict({"action":"preview","counterparty":self.customer.pk,"template":TEMPLATE,
                     "year":2027,"monthly":"20000","months":[1,2,3,4,10,11,12],"grouping":"periods"}, **overrides)

    def preview(self, **overrides):
        return self.client.post(reverse("customer_agreements") + self.scope, self.form(**overrides))

    def test_selected_address_and_profile_values_not_overridable(self):
        AgreementCustomerProfile.objects.create(counterparty=self.customer, signatory="Подписант покупателя",
            payment_rule="223_standard", receipt_channel="act", payment_days=7, payment_reference="Синтетическое основание", updated_by=self.actor)
        AgreementSupplierProfile.objects.create(organization=self.org, signatory="Подписант поставщика", updated_by=self.actor)
        AgreementVatPolicy.objects.create(organization=self.org, valid_from=date(2027,1,1), valid_until=date(2027,12,31),
            mode="included", rate=Decimal("5"), reference="Синтетическая запись", created_by=self.actor)
        response = self.preview(payment="10 дней", vat="Без НДС", scope="Подменённый перечень", customer_signatory="Подмена")
        self.assertEqual(response.status_code, 200)
        first, second = response.context["previews"]
        self.assertEqual(first["object_address"], "Тестовый адрес объекта")
        self.assertEqual(first["customer_signatory"], "Подписант покупателя")
        self.assertEqual(first["supplier_signatory"], "Подписант поставщика")
        self.assertIn("7 рабочих дней", first["payment"])
        self.assertIn("каждую неделю", first["cadence"])
        self.assertIn("электрооборудования", first["scope"])
        self.assertEqual([x["vat"] for x in (first, second)], [
            "В том числе НДС 5 % — 3809,52 руб.", "В том числе НДС 5 % — 2857,14 руб."])
        self.assertEqual(self.preview(object_address="Чужой адрес").status_code, 400)

    def test_missing_vat_and_ambiguous_address_never_inferred(self):
        response = self.preview()
        self.assertEqual(response.context["previews"][0]["vat"], "")
        self.assertEqual(response.context["previews"][0]["payment"], "")
        ClientOwnedObject.objects.create(client=self.customer, object_type="pool", address="Второй бассейн")
        self.assertEqual(self.preview().status_code, 400)
        self.assertEqual(self.preview(object_address="Второй бассейн").status_code, 200)
        self.assertEqual(vat_for_periods([], 2027, [1,2], Decimal("20")), "")

    def test_owner_profiles_payment_exception_and_non_overlapping_vat(self):
        c = reverse("customer_agreement_customer_profile", args=[self.customer.pk]) + self.scope
        o = reverse("customer_agreement_supplier_profile") + self.scope
        basic = {"payment_rule":"223_standard","receipt_channel":"act","payment_days":10,"payment_reference":"Пример"}
        self.client.post(c,basic)
        self.assertFalse(AgreementCustomerProfile.objects.exists())
        self.assertEqual(self.client.post(c,dict(basic,payment_rule="223_exception")).status_code,302)
        vat = {"action":"vat","valid_from":"2027-01-01","valid_until":"2027-12-31","mode":"exempt","reference":"Пример"}
        self.assertEqual(self.client.post(o,vat).status_code,302)
        self.assertEqual(self.client.post(o,dict(vat,valid_until="2027-06-30")).status_code,200)
        self.assertEqual(AgreementVatPolicy.objects.count(),1)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(c).status_code,403)
        self.assertEqual(self.client.get(o).status_code,403)

    def test_complete_annual_form_keeps_confirmed_trigger_and_sample_warning_in_every_output(self):
        AgreementCustomerProfile.objects.create(
            counterparty=self.customer, payment_rule="223_standard", receipt_channel="act",
            payment_days=7, payment_reference="Синтетическое основание", updated_by=self.actor,
        )
        url = reverse("customer_agreements") + self.scope
        preview = self.preview(monthly="20500", procurement_basis="условиями закупки по 223-ФЗ")
        first, second = preview.context["previews"]
        self.assertEqual([first["total"], second["total"]], ["82000.00", "61500.00"])
        self.assertEqual([first["months"], second["months"]], [
            ["Январь", "Февраль", "Март", "Апрель"], ["Октябрь", "Ноябрь", "Декабрь"],
        ])
        proof = ("с даты подписания Заказчиком акта оказанных услуг",
                 "применимость ссылки на 44-ФЗ в п. 2.1.3",
                 "в соответствии с условиями закупки по 223-ФЗ")
        token = preview.context["preview_token"]
        printed = self.client.post(url, {"action": "print", "preview_token": token})
        for fragment in proof:
            self.assertContains(preview, fragment, count=2)
            self.assertContains(printed, fragment, count=2)
        # The original form does not establish an end-of-month acceptance deadline.
        self.assertNotContains(printed, "По итогам календарного месяца услуги принимаются")
        self.client.post(url, {"action": "save", "preview_token": token})
        from pool_service.customer_agreement_models import CustomerAgreementDraft

        for draft, period in zip(CustomerAgreementDraft.objects.order_by("part"), (first, second), strict=True):
            word = self.client.get(reverse("customer_agreement_word", args=[draft.pk]) + self.scope)
            document = Document(BytesIO(b"".join(word.streaming_content)))
            text = "\n".join(p.text for p in document.paragraphs)
            for fragment in proof:
                self.assertIn(fragment, text)
            self.assertIn(period["total"], text)
            self.assertEqual([r.cells[0].text for r in document.tables[0].rows][1:], period["months"])
