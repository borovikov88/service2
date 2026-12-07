from calendar import monthrange
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django import forms

from .client_crm_models import ClientOwnedObject
from .customer_agreement_profiles import AgreementCustomerProfile, AgreementSupplierProfile, AgreementVatPolicy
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
        fields = ["pool_address", "signatory", "payment_rule", "receipt_channel", "payment_days", "payment_reference", "payment_funding", "legal_address", *BANK_LABELS]
        labels = {
            **BANK_LABELS, "legal_address": "Юридический адрес заказчика",
            "pool_address": "Адрес бассейна, если у клиента больше одного объекта",
            "signatory": "Подписант заказчика, должность и основание полномочий",
            "receipt_channel": "Документ приёмки, с которого считается срок",
            "payment_days": "Срок после подписания документа о приёмке, рабочих дней",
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


class AgreementSupplierProfileForm(forms.ModelForm):
    class Meta:
        model = AgreementSupplierProfile
        fields = ["signatory", "kpp", *BANK_LABELS]
        labels = {"signatory": "Подписант исполнителя, должность и основание полномочий", "kpp": "КПП", **BANK_LABELS}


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
