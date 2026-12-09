from calendar import monthrange
from datetime import date
from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError

from .customer_agreement_models import AgreementPurpose

MONTHS = tuple(enumerate(
    ("Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август",
     "Сентябрь", "Октябрь", "Ноябрь", "Декабрь"), 1
))
TEMPLATE = "pool-maintenance-annual-v3"
TITLE = "Договор № _____ на обслуживание бассейна"


class MaintenanceDraftForm(forms.Form):
    issuer = forms.TypedChoiceField(label="Исполнитель", required=False, coerce=int, empty_value=None,
                                    widget=forms.Select(attrs={"class": "form-select"}))
    counterparty = forms.IntegerField(min_value=1, max_value=9223372036854775807, widget=forms.HiddenInput)
    purpose = forms.ChoiceField(label="Назначение договора", choices=AgreementPurpose.choices, required=False)
    template = forms.ChoiceField(label="Шаблон", choices=[(TEMPLATE, "Годовое обслуживание бассейна")])
    year = forms.IntegerField(label="Год обслуживания", min_value=2000, max_value=2099)
    months = forms.TypedMultipleChoiceField(
        label="Месяцы обслуживания", choices=MONTHS, coerce=int, widget=forms.CheckboxSelectMultiple,
    )
    monthly = forms.DecimalField(label="В месяц, ₽", min_value=Decimal("0.01"), max_digits=12, decimal_places=2, localize=True)
    grouping = forms.ChoiceField(label="Как оформить", choices=[
        ("periods", "Отдельный договор на каждый непрерывный период"),
        ("one", "Один договор на все выбранные месяцы"),
        ("manual", "Разделить вручную"),
    ])
    split_before = forms.TypedMultipleChoiceField(
        label="Начать новый договор перед месяцем", required=False,
        choices=MONTHS, coerce=int, widget=forms.CheckboxSelectMultiple,
    )
    object_address = forms.CharField(label="Адрес бассейна из карточки", max_length=400, required=False, widget=forms.Select)
    procurement_basis = forms.CharField(label="Основание и требования закупки (если применимо)", max_length=1200, required=False, widget=forms.Textarea(attrs={"rows": 2}))

    first_date = forms.DateField(label="Дата начала в первом месяце (если позже 1-го числа)", required=False,
                                 widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    from_date = forms.DateField(label="Начало договора", required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    to_date = forms.DateField(label="Окончание договора", required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    description = forms.CharField(label="Перечень товаров или дополнительных услуг", required=False,
                                  max_length=4000, widget=forms.Textarea(attrs={"rows": 3}))
    price = forms.DecimalField(label="Общая стоимость, ₽", required=False, min_value=Decimal("0.01"),
                               max_digits=12, decimal_places=2, localize=True)
    extra_details = forms.CharField(label="Дополнительные реквизиты заказчика (ОКПО, лицевой счёт, получатель)",
                                   required=False, max_length=1000, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, issuer_choices=(), templates=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["issuer"].choices = issuer_choices
        self.fields["template"].choices = [
            ("auto", "По умолчанию для заказчика"), (TEMPLATE, "Годовое обслуживание бассейна"),
            *((str(t.pk), t.name) for t in templates),
        ]
        if self.is_bound and self.data.get("purpose") in (AgreementPurpose.GOODS, AgreementPurpose.SERVICES):
            for key in ("year", "monthly", "months", "grouping", "first_date", "split_before"):
                self.fields[key].disabled = True
                self.fields[key].required = False
            for key in ("from_date", "to_date", "price", "description"):
                self.fields[key].required = True

    def clean(self):
        data = super().clean()
        data["purpose"] = data.get("purpose") or AgreementPurpose.MAINTENANCE
        if data["purpose"] != AgreementPurpose.MAINTENANCE:
            if data.get("from_date") and data.get("to_date") and data["to_date"] < data["from_date"]:
                self.add_error("to_date", "Окончание должно быть не раньше начала.")
            return data
        months = sorted(set(data.get("months", [])))
        start = data.get("first_date")
        if start and months and data.get("year") and (start.year, start.month) != (data["year"], months[0]):
            self.add_error("first_date", "Укажите дату в первом выбранном месяце.")
        mode = data.get("grouping")
        boundaries = set(data.get("split_before", [])) if mode == "manual" else set()
        if boundaries and (not months or not boundaries <= set(months[1:])):
            raise ValidationError("Границы новых договоров ставьте перед выбранными месяцами, кроме первого.")
        groups = []
        for m in months:
            if not groups or m in boundaries or (mode == "periods" and m != groups[-1][-1] + 1):
                groups.append([])
            groups[-1].append(m)
        data["groups"] = groups
        return data


def build_documents(data, organization, counterparty, issuer=None):
    from .customer_agreement_defaults import CUSTOMER_DUTIES, SCOPE, WEEKLY, payment_terms, vat_for_periods

    crm = getattr(counterparty, "crm_profile", None)
    supplier = issuer or getattr(organization, "agreement_profile", None)
    customer = getattr(counterparty, "agreement_profile", None)
    year, monthly = data["year"], data["monthly"]
    policies = list(organization.agreement_vat_policies.filter(
        issuer=issuer, valid_from__year__lte=year, valid_until__year__gte=year,
    ))
    acceptance, payment = payment_terms(customer)
    shared = {
        "title": TITLE, "template": TEMPLATE, "year": year,
        "supplier": ((supplier.legal_name or supplier.name) if issuer else
                     (getattr(supplier, "legal_name", "") or organization.name)),
        "supplier_inn": (getattr(supplier, "inn", "") or ("" if issuer else organization.inn)) or "",
        "issuer_id": issuer.pk if issuer else None,

        "customer": (crm.legal_name if crm else "") or counterparty.name,
        "customer_inn": counterparty.inn or "", "customer_kpp": crm.kpp if crm else "",
        "monthly": f"{monthly:.2f}", "object_address": data["object_address"],
        "customer_signatory": customer.signatory if customer else "",
        "supplier_signatory": supplier.signatory if supplier else "",
        "acceptance": acceptance, "payment": payment,
        "procurement_basis": data["procurement_basis"], "scope": SCOPE,
        "cadence": WEEKLY, "customer_duties": CUSTOMER_DUTIES,
        "obligation": "Исполнитель оказывает указанные услуги, а Заказчик принимает и оплачивает их в порядке, предусмотренном договором.",
        "subject": "Обслуживание бассейна, включая все необходимые химические реагенты.",
    }
    names = dict(MONTHS)
    documents = [dict(
        shared, part=i, months=[names[m] for m in group],
        start=date(year, group[0], 1).strftime("%d.%m.%Y"),
        end=date(year, group[-1], monthrange(year, group[-1])[1]).strftime("%d.%m.%Y"),
        total=f"{monthly * len(group):.2f}",
        vat=vat_for_periods(policies, year, group, monthly * len(group)),
    ) for i, group in enumerate(data["groups"], 1)]

    from .customer_agreement_annual import legal_paragraphs

    for doc in documents:
        doc["draft_notice"] = (
            "Перед подписанием сверьте основание закупки и применимость ссылки на 44-ФЗ в п. 2.1.3. "
            "Пункт сохранён из исходного образца."
        )
        doc["paragraphs"] = legal_paragraphs(doc, organization, supplier, customer, issuer=issuer)
    return documents
