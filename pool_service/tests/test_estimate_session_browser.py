"""Opt-in real browser regression; disposable DB, no production/catalog requests.

Run with ESTIMATE_SESSION_BROWSER_TEST=1 and SERVICE2_SQLITE_LIVE_SERVER_TEST=1.
PLAYWRIGHT_CHROMIUM_EXECUTABLE may point to a locally installed Chromium.
"""
import os
from concurrent.futures import ThreadPoolExecutor
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import connections
from django.urls import reverse

from pool_service.estimate_models import PoolEstimateVersion
from pool_service.models import Organization, OrganizationAccess, Profile
from pool_service.security import set_security_pin
from pool_service.services.estimate_catalog import CatalogUnavailable


@skipUnless(os.environ.get("ESTIMATE_SESSION_BROWSER_TEST") == "1", "Explicit browser opt-in")
class EstimateSessionBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        self.user = User.objects.create_user("estimate-session-browser", password="test-pass")
        org = Organization.objects.create(name="Synthetic session test")
        OrganizationAccess.objects.create(user=self.user, organization=org, role="manager")
        profile, _ = Profile.objects.get_or_create(user=self.user)
        set_security_pin(profile, "1234")
        profile.automatic_lock_disabled = True
        profile.save(update_fields=["automatic_lock_disabled"])
        self.client.force_login(self.user)
        self.catalog = patch("pool_service.estimate_views.get_catalog", side_effect=CatalogUnavailable("Synthetic offline catalog"))
        self.catalog.start()
        self.addCleanup(self.catalog.stop)

    def db(self, callback):
        def run():
            try:
                return callback()
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(run).result(timeout=15)

    def test_autosave_unlock_retry_and_unknown_save_outcome(self):
        from playwright.sync_api import sync_playwright, expect
        expect.set_options(timeout=30000)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"), headless=True,
            )
            context = browser.new_context()
            context.add_cookies([{"name": "sessionid", "value": self.client.cookies["sessionid"].value, "url": self.live_server_url}])
            context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.live_server_url) else route.abort())
            page = context.new_page()
            page.clock.install()
            page.goto(self.live_server_url + reverse("pool_estimate_page"))
            expect(page.locator('#pe-blocks input[data-field="quantity"]').first).to_be_visible()
            page.evaluate("window.testPageIdentity = 'same-page'")
            page.locator('#pe-parameters [name="title"]').fill("Synthetic autosaved pool")
            page.locator('#pe-parameters [name="length"]').fill("9")
            page.clock.fast_forward(300001)
            expect(page.locator('#pe-autosave-status')).to_contain_text("Автосохранено", timeout=15000)
            version = self.db(lambda: PoolEstimateVersion.objects.latest("id"))
            self.assertEqual(version.snapshot["inputs"]["title"], "Synthetic autosaved pool")
            self.assertEqual(float(version.snapshot["inputs"]["length"]), 9)
            self.assertEqual(version.number, 1)
            page.clock.fast_forward(300001)
            self.assertEqual(self.db(lambda: PoolEstimateVersion.objects.count()), 1)

            # The active field has not blurred: autosave must commit its exact input.
            quantity = page.locator('#pe-blocks input[data-field="quantity"]:not([disabled])').first
            row_id = quantity.get_attribute("data-row")
            quantity.fill("17")
            page.clock.fast_forward(300001)
            expect(page.locator('#pe-status')).to_contain_text("Версия 2 сохранена автоматически", timeout=15000)
            version = self.db(lambda: PoolEstimateVersion.objects.latest("id"))
            rows = [r for b in version.snapshot["variants"]["economy"]["blocks"] for r in b["rows"]]
            self.assertEqual(float(next(r["quantity"] for r in rows if r["id"] == row_id)), 17)

            # A server-side lock discovered by Save opens above the existing dialog.
            page.locator('#pe-save').click()
            page.locator('#pe-save-form [name="note"]').fill("After PIN")
            page.evaluate("""async () => {
              await fetch('/security/lock/', {method:'POST', headers:{'X-CSRFToken':document.querySelector('[name=csrfmiddlewaretoken]').value,'X-Requested-With':'XMLHttpRequest'}});
            }""")
            page.locator('#pe-save-form button[type="submit"]').click()
            expect(page.locator('#session-lock-dialog')).to_be_visible()
            self.assertEqual(self.db(lambda: PoolEstimateVersion.objects.count()), 2)
            page.locator('#session-lock-pin').fill("9999")
            page.locator('[data-session-pin-form] button').click()
            expect(page.locator('[data-session-lock-error]')).to_contain_text("Неверный PIN")
            page.keyboard.press("Escape")
            expect(page.locator('#session-lock-dialog')).to_be_visible()
            page.locator('#session-lock-pin').fill("1234")
            page.locator('[data-session-pin-form] button').click()
            expect(page.locator('#session-lock-dialog')).not_to_be_visible()
            expect(page.locator('#pe-status')).to_contain_text("Версия 3 сохранена", timeout=15000)
            self.assertEqual(page.evaluate("window.testPageIdentity"), "same-page")
            self.assertEqual(self.db(lambda: PoolEstimateVersion.objects.latest("id").note), "After PIN")

            # A response lost AFTER commit must not cause another periodic write.
            def lose_save_response(route):
                if route.request.method == 'POST' and route.request.post_data_json.get('action') == 'save':
                    route.fetch()
                    route.abort()
                else:
                    route.continue_()
            page.route("**/estimates/api/", lose_save_response)
            page.locator('#pe-parameters [name="title"]').fill("Unknown response retained")
            page.clock.fast_forward(300001)
            expect(page.locator('#pe-autosave-status')).to_contain_text("приостановлено", timeout=15000)
            self.assertEqual(self.db(lambda: PoolEstimateVersion.objects.count()), 4)
            page.unroute("**/estimates/api/", lose_save_response)
            page.clock.fast_forward(600001)
            self.assertEqual(self.db(lambda: PoolEstimateVersion.objects.count()), 4)
            expect(page.locator('#pe-parameters [name="title"]')).to_have_value("Unknown response retained")
            page.locator('#pe-parameters button[type="submit"]').click()
            expect(page.locator('#pe-save')).to_be_enabled()
            expect(page.locator('#pe-status')).to_contain_text("Synthetic offline catalog", timeout=15000)
            page.locator('#pe-save').click()
            page.locator('#pe-save-form button[type="submit"]').click()
            expect(page.locator('#pe-status')).to_contain_text("Расчёт изменён в другой вкладке", timeout=15000)
            self.assertEqual(self.db(lambda: PoolEstimateVersion.objects.count()), 4)

            # A lost manual response for a NEW project must also pause the timer.
            manual = context.new_page()
            manual.clock.install()
            manual.goto(self.live_server_url + reverse("pool_estimate_page"))
            expect(manual.locator('#pe-save')).to_be_enabled()
            manual.locator('#pe-parameters [name="title"]').fill("Manual response lost")
            manual.locator('#pe-parameters button[type="submit"]').click()
            expect(manual.locator('#pe-save')).to_be_enabled()
            expect(manual.locator('#pe-status')).to_contain_text("Synthetic offline catalog", timeout=15000)
            manual.route("**/estimates/api/", lose_save_response)
            manual.locator('#pe-save').click()
            manual.locator('#pe-save-form button[type="submit"]').click()
            expect(manual.locator('#pe-autosave-status')).to_contain_text("приостановлено", timeout=15000)
            manual.locator('[data-close="pe-save-dialog"]').click()
            manual.unroute("**/estimates/api/", lose_save_response)
            manual.clock.fast_forward(600001)
            self.assertEqual(self.db(lambda: PoolEstimateVersion.objects.count()), 5)
            expect(manual.locator('#pe-parameters [name="title"]')).to_have_value("Manual response lost")

            # The idle timer uses the same modal, including on a phone-sized viewport.
            self.db(lambda: Profile.objects.filter(user=self.user).update(automatic_lock_disabled=False))
            mobile = context.new_page()
            mobile.set_viewport_size({"width": 390, "height": 844})
            mobile.clock.install()
            mobile.goto(self.live_server_url + reverse("pool_estimate_page"))
            expect(mobile.locator('#pe-save')).to_be_enabled()
            mobile.locator('#pe-parameters [name="title"]').fill("Mobile preserved")
            mobile.clock.fast_forward(300001)
            expect(mobile.locator('#session-lock-dialog')).to_be_visible(timeout=15000)
            mobile.locator('#session-lock-pin').fill("1234")
            mobile.locator('[data-session-pin-form] button').click()
            expect(mobile.locator('#session-lock-dialog')).not_to_be_visible()
            expect(mobile.locator('#pe-autosave-status')).to_contain_text("Автосохранено", timeout=15000)
            expect(mobile.locator('#pe-parameters [name="title"]')).to_have_value("Mobile preserved")
            work_price = mobile.locator('#pe-blocks input[data-field="price"][data-block="construction"]').first
            work_price.fill("123")
            mobile.evaluate("window.RovikSession.lock()")
            expect(mobile.locator('#session-lock-dialog')).to_be_visible()
            expect(mobile.locator('#pe-price-dialog')).to_be_visible()
            self.assertEqual(mobile.evaluate("document.activeElement.closest('dialog').id"), "session-lock-dialog")
            mobile.locator('#session-lock-pin').fill("1234")
            mobile.locator('[data-session-pin-form] button').click()
            expect(mobile.locator('#session-lock-dialog')).not_to_be_visible()
            mobile.locator('#pe-price-dialog [data-price-choice="all"]').click()
            expect(mobile.locator('#pe-price-dialog')).not_to_be_visible()
            context.close()
            browser.close()
