import os
from pathlib import Path
from unittest import skipUnless
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.urls import reverse
from pool_service.models import Client, Organization, OrganizationAccess
from pool_service.client_crm_models import ClientOwnedObject
from pool_service.customer_agreement_profiles import AgreementIssuer
from .test_crm_lead_kanban_browser import _bounded_browser_process


@skipUnless(os.environ.get("CUSTOMER_AGREEMENTS_BROWSER_TEST") == "1", "Opt-in Chromium test")
class CustomerAgreementsBrowserTests(StaticLiveServerTestCase):
    def test_preview_print_and_save(self):
        owner = get_user_model().objects.create_user("test-agreement-browser-owner")
        org = Organization.objects.create(name="Тестовый исполнитель")
        OrganizationAccess.objects.create(user=owner, organization=org, role="owner")
        customer = Client.objects.create(organization=org, name="Тестовый бассейн", client_type="legal")
        ClientOwnedObject.objects.create(client=customer, object_type="pool", address="Проверочный адрес")
        issuer = AgreementIssuer.objects.create(
            organization=org, name="Тестовое ИП", legal_name="Индивидуальный предприниматель Тестов",
            is_entrepreneur=True, inn="100000000003", legal_address="Проверочный адрес исполнителя", updated_by=owner,
        )
        self.client.force_login(owner)
        fixture = {
            "base": self.live_server_url,
            "path": reverse("customer_agreements") + f"?org_id={org.pk}",
            "createPath": reverse("customer_agreement_create") + f"?org_id={org.pk}",
            "overview": reverse("crm_index") + f"?org_id={org.pk}",
            "issuer": str(issuer.pk),
            "cookieName": settings.SESSION_COOKIE_NAME,
            "cookie": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
        }
        code, output = _bounded_browser_process(
            ["node", str(Path(__file__).with_name("customer_agreements.browser.cjs"))], fixture
        )
        self.assertEqual(code, 0, output)
