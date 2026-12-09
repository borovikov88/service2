from calendar import monthrange
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django import forms
from django.core.validators import RegexValidator

from .client_crm_models import ClientOwnedObject
from .customer_agreement_profiles import AgreementCustomerProfile, AgreementIssuer, AgreementSupplierProfile, AgreementVatPolicy
from .models import Pool

WEEKLY = "В стоимость входит один плановый выезд специалиста каждую неделю в месяцы обслуживания."
SCOPE = (
    "Проверка работы электрооборудования бассейна, автоматики электробезопасности и пневматической системы; "
    "проверка герметичности гидравлической системы, состояния фильтра, ванны бассейна и воды; "
    "регулировка таймера фильтрации и нагревателя."
)
CUSTOMER_DUTIES = (
    "Заказчик обеспечивает доступ к бассейну и техническому помещению. "
    "Контроль свободного и связанного хлора и pH перед занятиями, ведение журнала и сообщение "
    "об отклонениях выполняет Заказчик."
)
RULES = (
    ("", "Не подтверждено"),
    ("223_standard", "223-ФЗ: обычный срок"),
    ("223_exception", "223-ФЗ: иной срок по подтверждённому основанию"),
    ("44_eis", "44-ФЗ: приёмка через ЕИС"),
    ("44_paper", "44-ФЗ: подтверждённая приёмка без ЕИС"),
    ("custom", "Иной подтверждённый порядок"),
)
LIMITS = {"223_standard": 7, "44_eis": 7, "44_paper": 10}
BANK_LABELS = {
    "settlement_account": "Расчётный счёт", "bank_name": "Банк",
    "correspondent_account": "Корреспондентский счёт", "bank_bik": "БИК",
}


class AgreementCustomerProfileForm(forms.ModelForm):
    payment_rule = forms.ChoiceField(choices=RULES, required=False, label="Подтверждённый порядок оплаты")

    class Meta:
        model = AgreementCustomerProfile
        fields = ["pool_address", "signatory", "payment_rule", "receipt_channel", "payment_days", "payment_reference", "payment_funding", "procurement_basis", "extra_details", "legal_address", *BANK_LABELS]
        labels = {
            **BANK_LABELS, "legal_address": "Юридический адрес заказчика",
            "pool_address": "Адрес бассейна, если у клиента больше одного объекта",
            "signatory": "Подписант заказчика, должность и основание полномочий",
            "receipt_channel": "Документ приёмки, с которого считается срок",
            "payment_days": "Срок после подписания документа о приёмке, рабочих дней",
            "procurement_basis": "Основание закупки для договоров",
            "extra_details": "Дополнительные реквизиты (ОКПО, лицевой счёт, получатель)",
            "payment_funding": "Источник средств после «за счёт» (если установлен договором)",
            "payment_reference": "Источник: актуальный договор, закупка, пункт положения или иное основание",
        }

    def clean(self):
        data = super().clean()
        rule, days, ref, channel = (data.get(key) for key in ("payment_rule", "payment_days", "payment_reference", "receipt_channel"))
        if rule and (days is None or not 1 <= days <= 365):
            self.add_error("payment_days", "Укажите подтверждённый срок в рабочих днях.")
        if rule and not ref:
            self.add_error("payment_reference", "Укажите, чем подтверждены условия именно для этого клиента.")
        if rule and not channel:
            self.add_error("receipt_channel", "Выберите документ приёмки.")
        if rule in {"44_eis", "44_paper"} and channel and channel != ("eis" if rule == "44_eis" else "act"):
            self.add_error("receipt_channel", "Документ приёмки не соответствует выбранному порядку.")
        if not rule and (days is not None or ref or channel):
            self.add_error("payment_rule", "Выберите подтверждённый порядок или оставьте все реквизиты оплаты пустыми.")
        if rule in LIMITS and days is not None and days > LIMITS[rule]:
            self.add_error("payment_days", f"Для выбранного порядка укажите не более {LIMITS[rule]} рабочих дней.")
        return data


INN_VALIDATOR = RegexValidator(r"\A(?:[0-9]{10}|[0-9]{12})\Z", "Укажите 10 или 12 цифр ИНН.")
SUPPLIER_FIELDS = ["legal_name", "legal_address", "ogrn", "signatory", "kpp", *BANK_LABELS]
SUPPLIER_LABELS = {
    "legal_name": "Полное наименование в договоре", "legal_address": "Юридический адрес исполнителя",
    "ogrn": "ОГРН или ОГРНИП", "signatory": "Подписант, должность и основание полномочий",
    "kpp": "КПП", **BANK_LABELS,
}


class AgreementSupplierProfileForm(forms.ModelForm):
    inn = forms.CharField(label="ИНН для договора", max_length=12, required=False, validators=[INN_VALIDATOR])

    def clean_inn(self):
        value = self.cleaned_data["inn"]
        org = self.instance.organization
        if AgreementIssuer.objects.filter(organization=org, inn=value or (org.inn or "").strip()).exists():
            raise forms.ValidationError("Исполнитель с этим ИНН уже есть в этом разделе.")
        return value

    class Meta:
        model = AgreementSupplierProfile
        fields = ["inn", *SUPPLIER_FIELDS]
        labels = SUPPLIER_LABELS


class AgreementIssuerForm(forms.ModelForm):
    inn = forms.CharField(label="ИНН", max_length=12, validators=[INN_VALIDATOR])

    class Meta:
        model = AgreementIssuer
        fields = ["name", "inn", "is_entrepreneur", *SUPPLIER_FIELDS, "city", "phone", "is_active"]
        labels = {
            "name": "Краткое название в списке", "city": "Город заключения договора", "phone": "Телефон",
            "is_entrepreneur": "Индивидуальный предприниматель",
            "is_active": "Доступен для новых договоров", **SUPPLIER_LABELS,
        }

    def __init__(self, *args, organization, **kwargs):
        self.organization = organization
        super().__init__(*args, **kwargs)
        self.fields["legal_name"].required = True

    def clean(self):
        data = super().clean()
        inn = data.get("inn")
        if inn:
            if len(inn) != (12 if data.get("is_entrepreneur") else 10):
                self.add_error("inn", "Для ИП нужен ИНН из 12 цифр; для организации — из 10.")
            primary = getattr(self.organization, "agreement_profile", None)
            primary_inn = getattr(primary, "inn", "") or (self.organization.inn or "").strip()
            if inn == primary_inn or AgreementIssuer.objects.filter(
                organization=self.organization, inn=inn
            ).exclude(pk=self.instance.pk).exists():
                self.add_error("inn", "Исполнитель с этим ИНН уже есть в этом разделе.")
        if data.get("is_entrepreneur") and data.get("kpp"):
            self.add_error("kpp", "У ИП нет КПП.")
        ogrn = data.get("ogrn")
        if ogrn and (not ogrn.isascii() or not ogrn.isdecimal() or len(ogrn) != (15 if data.get("is_entrepreneur") else 13)):
            self.add_error("ogrn", "Укажите 15 цифр ОГРНИП или 13 цифр ОГРН.")
        return data


class AgreementVatPolicyForm(forms.ModelForm):
    rate = forms.DecimalField(label="Ставка НДС, %", min_value=0, max_value=100, max_digits=5, decimal_places=2, localize=True, required=False)

    class Meta:
        model = AgreementVatPolicy
        fields = ["valid_from", "valid_until", "mode", "rate", "reference"]
        labels = {"valid_from": "Действует с", "valid_until": "Действует по",
                  "mode": "НДС для договоров", "reference": "Основание или подтверждение бухгалтерии"}
        widgets = {"valid_from": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "valid_until": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def clean(self):
        data = super().clean()
        start, end = data.get("valid_from"), data.get("valid_until")
        if start and end and end < start:
            self.add_error("valid_until", "Дата окончания должна быть не раньше начала.")
        mode, rate = data.get("mode"), data.get("rate")
        if mode and ((mode == "exempt" and rate is not None) or (mode == "included" and rate is None)):
            self.add_error("rate", "Для «Без НДС» оставьте ставку пустой; для включённого НДС укажите ставку.")
        return data


def service_addresses(organization, counterparty):
    if counterparty.organization_id != organization.pk:
        return []
    profile = getattr(counterparty, "agreement_profile", None)
    if profile and profile.pool_address.strip():
        return [profile.pool_address.strip()]
    live = Pool.objects.filter(organization=organization, client=counterparty, object_type=Pool.OBJECT_TYPE_POOL)
    cards = ClientOwnedObject.objects.filter(client=counterparty, object_type=ClientOwnedObject.TYPE_POOL)
    unique = {}
    for value in [*live.order_by("pk").values_list("address", flat=True)[:50],
                  *cards.order_by("pk").values_list("address", flat=True)[:50]]:
        value = " ".join((value or "").split())
        if value:
            unique.setdefault(value.casefold(), value)
    return list(unique.values())


def payment_terms(profile):
    if not profile or not profile.payment_rule or not profile.payment_days or not profile.payment_reference or not profile.receipt_channel:
        return "", ""
    eis = profile.receipt_channel == "eis"
    acceptance = (
        "Приёмка оформляется документом о приёмке в ЕИС." if eis
        else "По итогам календарного месяца услуги принимаются по акту оказанных услуг."
    )
    basis = "документа о приёмке в ЕИС" if eis else "акта оказанных услуг (документа о приёмке)"
    days = profile.payment_days
    label = "рабочих дней"
    if days % 100 not in range(11, 15):
        label = {1: "рабочий день", 2: "рабочих дня", 3: "рабочих дня", 4: "рабочих дня"}.get(days % 10, label)
    payment = f"Срок оплаты: {days} {label} с даты подписания Заказчиком {basis}."
    return acceptance, payment


def vat_for_periods(policies, year, months, total):
    """Only assert VAT when one confirmed policy covers all service days in this draft."""
    start = date(year, months[0], 1)
    end = date(year, months[-1], monthrange(year, months[-1])[1])
    return vat_for_dates(policies, start, end, total)


def vat_for_dates(policies, start, end, total):
    covering = [p for p in policies if p.valid_from <= start and p.valid_until >= end]
    touching = [p for p in policies if p.valid_from <= end and p.valid_until >= start]
    if len(covering) != 1 or len(touching) != 1:
        return ""
    policy = covering[0]
    if policy.mode == "exempt":
        return "Без НДС."
    if policy.mode != "included" or policy.rate is None:
        return ""
    vat = (total * policy.rate / (Decimal(100) + policy.rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    percent = format(policy.rate.normalize(), "f").replace(".", ",")
    return f"В том числе НДС {percent} % — {f'{vat:.2f}'.replace('.', ',')} руб."
