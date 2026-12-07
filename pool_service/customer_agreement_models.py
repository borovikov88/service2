"""Contract drafts; saving never confirms operational CRM terms or writes to 1C."""
from django.conf import settings
from django.db import models


class CustomerAgreementDraft(models.Model):
    organization = models.ForeignKey("Organization", on_delete=models.PROTECT)
    counterparty = models.ForeignKey("Client", on_delete=models.PROTECT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    batch = models.UUIDField(editable=False)
    part = models.PositiveSmallIntegerField()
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
