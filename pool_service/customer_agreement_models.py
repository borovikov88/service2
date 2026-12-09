"""Contract drafts; saving never confirms operational CRM terms or writes to 1C."""
from django.conf import settings
from django.db import models


class CustomerAgreementDraft(models.Model):
    organization = models.ForeignKey("Organization", on_delete=models.PROTECT)
    counterparty = models.ForeignKey("Client", on_delete=models.PROTECT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    batch = models.UUIDField(editable=False)
    part = models.PositiveSmallIntegerField()
    template_revision = models.ForeignKey("AgreementTemplateRevision", null=True, blank=True, on_delete=models.PROTECT)
    template_version = models.CharField(max_length=32)
    snapshot = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["batch", "part"], name="customer_agreement_batch_part_unique"),
        ]
        indexes = [
            models.Index(fields=["organization", "-id"], name="customer_agreement_org_idx"),
        ]


class AgreementPurpose(models.TextChoices):
    MAINTENANCE = "maintenance", "Обслуживание"
    GOODS = "goods", "Поставка товаров"
    SERVICES = "services", "Дополнительные услуги"


class AgreementTemplate(models.Model):
    organization = models.ForeignKey("Organization", on_delete=models.PROTECT)
    name = models.CharField(max_length=140)
    purpose = models.CharField(max_length=16, choices=AgreementPurpose.choices)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name", "pk"]
        constraints = [models.UniqueConstraint(fields=["organization", "purpose", "name"], name="agr_template_name_uq")]


class AgreementTemplateRevision(models.Model):
    template = models.ForeignKey(AgreementTemplate, on_delete=models.PROTECT, related_name="revisions")
    number = models.PositiveIntegerField()
    document = models.BinaryField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-number"]
        constraints = [models.UniqueConstraint(fields=["template", "number"], name="agr_template_rev_uq")]


class MadouAgreementDefault(models.Model):
    organization = models.ForeignKey("Organization", on_delete=models.CASCADE)
    purpose = models.CharField(max_length=16, choices=AgreementPurpose.choices)
    template = models.ForeignKey(AgreementTemplate, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "purpose"], name="agr_madou_default_uq")]


class ClientAgreementDefault(models.Model):
    client = models.ForeignKey("Client", on_delete=models.CASCADE)
    purpose = models.CharField(max_length=16, choices=AgreementPurpose.choices)
    template = models.ForeignKey(AgreementTemplate, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["client", "purpose"], name="agr_client_default_uq")]
