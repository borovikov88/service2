"""Contract-specific details. These profiles do not write to 1C or change accounting."""
from django.conf import settings
from django.db import models


class SupplierRequisites(models.Model):
    legal_name = models.CharField(max_length=255, blank=True)
    legal_address = models.CharField(max_length=400, blank=True)
    ogrn = models.CharField(max_length=15, blank=True)
    signatory = models.CharField(max_length=400, blank=True)
    kpp = models.CharField(max_length=20, blank=True)
    settlement_account = models.CharField(max_length=20, blank=True)
    bank_name = models.CharField(max_length=255, blank=True)
    correspondent_account = models.CharField(max_length=20, blank=True)
    bank_bik = models.CharField(max_length=9, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class AgreementSupplierProfile(SupplierRequisites):
    inn = models.CharField(max_length=12, blank=True)
    organization = models.OneToOneField("Organization", on_delete=models.PROTECT, related_name="agreement_profile")


class AgreementIssuer(SupplierRequisites):
    """A distinct legal issuer within a CRM workspace, not a second CRM tenant."""
    organization = models.ForeignKey("Organization", on_delete=models.PROTECT, related_name="agreement_issuers")
    name = models.CharField(max_length=120)
    inn = models.CharField(max_length=12)
    is_entrepreneur = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    city = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "inn"], name="agreement_issuer_org_inn_uq"),
        ]


class AgreementCustomerProfile(models.Model):
    counterparty = models.OneToOneField("Client", on_delete=models.PROTECT, related_name="agreement_profile")
    pool_address = models.CharField(max_length=400, blank=True)
    signatory = models.CharField(max_length=400, blank=True)
    legal_address = models.CharField(max_length=400, blank=True)
    settlement_account = models.CharField(max_length=20, blank=True)
    bank_name = models.CharField(max_length=255, blank=True)
    correspondent_account = models.CharField(max_length=20, blank=True)
    bank_bik = models.CharField(max_length=9, blank=True)
    procurement_basis = models.CharField(max_length=1200, blank=True)
    extra_details = models.CharField(max_length=1000, blank=True)
    payment_funding = models.CharField(max_length=255, blank=True)
    payment_rule = models.CharField(max_length=32, blank=True)
    receipt_channel = models.CharField(max_length=16, blank=True, choices=[("act", "Акт вне ЕИС"), ("eis", "Документ о приёмке в ЕИС")])
    payment_days = models.PositiveSmallIntegerField(null=True, blank=True)
    payment_reference = models.CharField(max_length=500, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)


class AgreementVatPolicy(models.Model):
    organization = models.ForeignKey("Organization", on_delete=models.PROTECT, related_name="agreement_vat_policies")
    issuer = models.ForeignKey(AgreementIssuer, null=True, blank=True, on_delete=models.PROTECT, related_name="vat_policies")
    valid_from = models.DateField()
    valid_until = models.DateField()
    mode = models.CharField(max_length=16, choices=[("included", "НДС включён в цену"), ("exempt", "Без НДС")])
    rate = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    reference = models.CharField(max_length=500)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-valid_from", "-pk"]
        constraints = [
            models.CheckConstraint(condition=models.Q(valid_until__gte=models.F("valid_from")),
                                   name="agreement_vat_valid_dates"),
            models.CheckConstraint(condition=(
                models.Q(mode="included", rate__isnull=False, rate__gte=0, rate__lte=100)
                | models.Q(mode="exempt", rate__isnull=True)
            ), name="agreement_vat_mode_rate"),
        ]
