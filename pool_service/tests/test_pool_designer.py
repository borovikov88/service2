import json
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client as HttpClient, TestCase
from django.urls import reverse

from pool_service.estimate_models import PoolDesignProject, PoolEstimate
from pool_service.models import Client, Organization, OrganizationAccess
from .test_estimate_designer import takeoff


class PoolDesignerTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Design office")
        self.other = Organization.objects.create(name="Separate office")
        self.user = get_user_model().objects.create_user("pool-drawing")
        OrganizationAccess.objects.create(user=self.user, organization=self.org, role="manager")
        self.client.force_login(self.user)
        self.identifier = uuid4()
        self.page = reverse("pool_designer")
        self.library = reverse("pool_designer_projects")
        self.project = reverse("pool_designer_project", args=[self.identifier])
        self.scope = f"?organization={self.org.pk}"
        self.doc = {"format":"aqualine.pool-pilot/6", "project":{"name":"Чаша", "client":"Заказчик", "linerWidth":"1.8"}}

    def put(self, revision, doc=None, scope=None):
        return self.client.put(self.project + (self.scope if scope is None else scope),
                               json.dumps({"revision":revision, "document":self.doc if doc is None else doc}),
                               content_type="application/json")

    def test_drawings_save_replay_and_conflict(self):
        self.assertEqual(self.put(0).status_code, 201)
        self.assertEqual(self.put(0).json()["revision"], 1)
        updated = {**self.doc, "project":{**self.doc["project"], "linerWidth":"2.05"}}
        self.assertEqual(self.put(1, updated).json()["revision"], 2)
        self.assertEqual(self.put(1, updated).json()["revision"], 2)
        self.assertEqual(self.put(1).status_code, 409)
        self.assertEqual(self.client.get(self.project+self.scope).json()["document"], updated)
        self.assertEqual(PoolDesignProject.objects.count(), 1)
        self.assertEqual(self.put(2, {"format":"other", "project":{}}).status_code, 400)

    def test_library_access_and_contact_names(self):
        Client.objects.create(organization=self.org, name="Клиент из справочника")
        Client.objects.create(organization=self.other, name="Клиент другой организации")
        self.put(0)
        data = self.client.get(self.library+self.scope).json()
        self.assertEqual(data["projects"][0]["id"], str(self.identifier))
        self.assertEqual(set(data["clients"]), {"Клиент из справочника", "Заказчик"})
        other = f"?organization={self.other.pk}"
        for url in (self.page, self.library, self.project):
            self.assertEqual(self.client.get(url+other).status_code, 403)
        self.assertEqual(self.put(1, scope=other).status_code, 403)
        self.assertEqual(self.client.get(self.library).status_code, 403)
        OrganizationAccess.objects.create(user=self.user, organization=self.other, role="owner")
        self.assertEqual(self.client.get(self.project+other).status_code, 404)
        self.assertEqual(self.put(0, scope=other).status_code, 201)
        self.assertEqual(PoolDesignProject.objects.count(), 2)
        self.client.logout()
        self.assertEqual(self.client.get(self.page).status_code, 302)
        self.assertEqual(self.client.get(self.project+self.scope).status_code, 302)

    def test_transfer_is_validated_scoped_and_csrf_protected(self):
        strict = HttpClient(enforce_csrf_checks=True)
        strict.force_login(self.user)
        view = strict.get(self.page+self.scope)
        self.assertContains(view, 'id="create-estimate"')
        self.assertContains(view, 'data-draft-scope="'+str(self.user.pk)+'.'+str(self.org.pk)+'"')
        self.assertContains(view, 'id="estimate-transfer"')
        calc = reverse("pool_estimate_page")
        payload = {"takeoff": json.dumps(takeoff())}
        self.assertEqual(strict.post(calc+self.scope, payload).status_code, 403)
        self.assertEqual(strict.put(self.project+self.scope, "{}", content_type="application/json").status_code, 403)
        token = strict.cookies["csrftoken"].value
        response = strict.post(calc+self.scope, payload, HTTP_X_CSRFTOKEN=token)
        self.assertContains(response, 'id="pe-initial-takeoff"')
        self.assertEqual(response.context["designer_import"]["title"], takeoff()["title"])
        self.assertEqual(strict.post(calc+f"?organization={self.other.pk}", payload, HTTP_X_CSRFTOKEN=token).status_code, 403)
        self.assertEqual(strict.post(calc, payload, HTTP_X_CSRFTOKEN=token).status_code, 400)
        self.assertEqual(strict.post(calc+self.scope, {"takeoff":"{}"}, HTTP_X_CSRFTOKEN=token).status_code, 400)
        self.assertEqual(PoolEstimate.objects.count(), 0)
