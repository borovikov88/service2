from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase
from django.urls import reverse

from pool_service.communication_models import ChannelConnection, CommunicationAccess, CommunicationChannel, Conversation, ConversationMessage, MessageAttachment
from pool_service.crm_commercial_models import CrmLead
from pool_service.models import Organization, OrganizationAccess
from pool_service.site_widgets import SESSION_AGE, WidgetForm, revision
from pool_service.tests.test_crm_lead_intake import LeadIntakeFixture


class SiteWidgetTests(LeadIntakeFixture, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.origin = "https://pool.example"
        self.channel.kind = CommunicationChannel.KIND_WEBSITE
        self.channel.save()
        self.options = dict(origin=self.origin, title="Консультант", greeting="Hello & welcome", max_url="", enabled=True)
        self.connection.settings = {"site_widget": self.options}
        self.connection.save()
        self.url = reverse("site_widget_public", args=[self.connection.public_id])

    def post(self, action, grant=None, **fields):
        return self.client.post(self.url, {"action": action, "session": grant, **fields}, content_type="application/json",
                                HTTP_ORIGIN=self.origin)

    def send(self, session, text="Question"):
        return self.post("send", session, name="Test Visitor", phone="+1 202 555 0124", body=text, message_id="3" * 32)

    def test_public_flow_lead_reply_and_attachment(self):
        preflight = self.client.options(self.url, HTTP_ORIGIN=self.origin, HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST")
        self.assertEqual(preflight["Access-Control-Allow-Origin"], self.origin)
        self.assertNotIn("Access-Control-Allow-Credentials", preflight)
        config = self.client.get(self.url, HTTP_ORIGIN=self.origin)
        self.assertIn("Hello &amp; welcome", config.json()["html"])
        self.assertNotIn("max.ru", config.json()["html"])
        session = self.post("start").json()["session"]
        self.assertEqual(self.send(session).status_code, 201)
        self.assertEqual(self.send(session).status_code, 200)
        self.assertEqual(self.send(session, "Changed").status_code, 409)
        self.assertEqual(ConversationMessage.objects.count(), 1)
        self.deliver()
        self.assertEqual(CrmLead.objects.filter(organization=self.org).count(), 1)
        c = Conversation.objects.get(connection=self.connection)
        m = ConversationMessage.objects.create(conversation=c, direction="out", body="Answer", delivery_status="pending")
        a = MessageAttachment.objects.create(message=m, original=ContentFile(b"Sample", name="note.txt"),
                                             original_name="note.txt", original_size=6)
        reply = self.post("poll", session).json()["messages"]
        self.assertEqual(reply, [{"id": m.pk, "body": "Answer", "attachments": [{"id": a.pk, "name": "note.txt"}]}])
        response = self.post("attachment",session,attachment_id=a.pk)
        self.assertEqual(b"".join(response.streaming_content),b"Sample")
        self.assertEqual(self.post("ack", session, message_ids=[m.pk]).status_code,200)
        self.assertEqual(self.post("poll", session).json()["messages"], [])
        m.refresh_from_db()
        self.assertEqual(m.delivery_status, "delivered")

    def test_resumed_chat_keeps_its_original_contact(self):
        session = self.post("start").json()["session"]
        self.assertEqual(self.send(session).status_code, 201)
        con = Conversation.objects.get(connection=self.connection)
        contact = (con.participant_name, con.provider_phone)
        self.assertEqual(self.post("send", session, name="Another", phone="+1 202 555 0199",
            body="New", message_id="a"*32).status_code, 409)
        self.assertEqual(self.post("send", session, name="", phone="", body="Follow-up",
                                   message_id="b"*32).status_code, 201)
        self.assertEqual(self.post("send", session, name="Retyped", phone="+12025550124", body="Another message",
                                   message_id="c"*32).status_code, 201)
        con.refresh_from_db()
        self.assertEqual((con.participant_name, con.provider_phone), contact)
        self.assertEqual(con.messages.count(), 3)

    def test_messages_keep_their_own_page_on_navigation_and_retry(self):
        grant = self.post("start").json()["session"]
        contact = {"name": "Test Visitor", "phone": "+1 202 555 0124"}
        first = {"body": "Product question", "message_id": "1" * 32, **contact}
        self.assertEqual(self.post("send", grant, **first,
            page_path="/index.php?route=product/product&product_id=42&utm_source=test&token=private#details").status_code, 201)
        self.assertEqual(self.post("send", grant, **first, page_path="/another/").status_code, 200)
        second = {"body": "Service question", "message_id": "2" * 32}
        self.assertEqual(self.post("send", grant, **second, page_path="/services/?page_id=23&email=private").status_code, 201)
        messages = ConversationMessage.objects.order_by("id")
        product = self.origin + "/index.php?route=product/product&product_id=42"
        service = self.origin + "/services/?page_id=23"
        self.assertEqual(list(messages.values_list("body", "website_page_url")),
                         [(first["body"], product), (second["body"], service)])

        self.deliver()
        self.client.force_login(self.user)
        dialog = self.client.get(reverse("communications_conversations"),
            {"org_id": self.org.pk, "conversation": messages[0].conversation.uuid})
        self.assertContains(dialog, 'href="' + product.replace("&", "&amp;") + '"')
        self.assertContains(dialog, 'href="' + service + '"')
        lead = CrmLead.objects.get(organization=self.org)
        activity = reverse("crm_lead_activity", args=[lead.pk])
        params = {"org_id": self.org.pk, "type": "message"}
        items = self.client.get(activity, params).json()["items"]
        self.assertEqual({item["website_page_url"] for item in items}, {product, service})
        CommunicationAccess.objects.filter(user=self.user, organization=self.org).update(can_view_conversations=False)
        denied = self.client.get(activity, params)
        self.assertNotIn(product.encode(), denied.content)
        self.assertNotIn(service.encode(), denied.content)

    def test_missing_and_invalid_pages_do_not_block_or_relabel_messages(self):
        grant = self.post("start").json()["session"]
        self.assertEqual(self.send(grant).status_code, 201)
        first = ConversationMessage.objects.get()
        self.assertIsNone(first.website_page_url)
        self.assertEqual(self.post("send", grant, body=first.body, message_id=first.external_id, page_path="/later/").status_code, 200)
        for index, path in enumerate(("https://another.example/path", "//another.example/path", "/%2Felsewhere",
                                      "/bad%0Apath", "/" + "x" * 2048, {"unexpected": True},
                                      "/accounts/reset/synthetic-ticket/", "/invitations/synthetic-ticket",
                                      "/?unknown_product=12", "/?route=unknown", "/?cat=2&cat=4", "/#/products/3"), 10):
            with self.subTest(path=str(path)[:40]):
                self.assertEqual(self.post("send", grant, body="Follow-up", message_id=f"{index:032x}", page_path=path).status_code, 201)
        self.assertFalse(ConversationMessage.objects.filter(website_page_url__isnull=False).exists())

    def test_plain_cms_pages_remain_distinct(self):
        grant = self.post("start").json()["session"]
        self.assertEqual(self.send(grant).status_code, 201)
        for index, (path, expected) in enumerate((
                ("/?cat=23&token=private", "/?cat=23"),
                ("/?product=pool-pump#reviews", "/?product=pool-pump"),
                ("/?utm_campaign=example", "/"),
                ("/catalog/pumps/?utm_campaign=example", "/catalog/pumps/")), 10):
            with self.subTest(path=path):
                mid = f"{index:032x}"
                self.assertEqual(self.post("send", grant, body="Question", message_id=mid, page_path=path).status_code, 201)
                self.assertEqual(ConversationMessage.objects.get(external_id=mid).website_page_url, self.origin + expected)

    def test_org_site_and_visitor_boundaries_timeout_and_disable(self):
        with patch("django.core.signing.time.time", return_value=100000):
            old = self.post("start").json()["session"]
        with patch("django.core.signing.time.time", return_value=100001 + SESSION_AGE):
            self.assertEqual(self.send(old).status_code,403)
        grant = self.post("start").json()["session"]
        self.assertEqual(self.send(grant).status_code,201)
        self.assertEqual(self.post("poll",self.post("start").json()["session"]).status_code,404)
        self.assertEqual(self.client.get(self.url, HTTP_ORIGIN="https://another.example").status_code,403)
        other = Organization.objects.create(name="Second test company")
        channel = CommunicationChannel.objects.create(organization=other,kind="website",name="Website")
        con = ChannelConnection.objects.create(channel=channel, name="Other", external_id="second",
                                               settings={"site_widget": self.options})
        self.url = reverse("site_widget_public", args=[con.public_id])
        self.assertEqual(self.send(grant).status_code,403)
        self.assertFalse(Conversation.objects.filter(organization=other).exists())
        con.settings["site_widget"]["enabled"] = False
        con.save()
        self.assertEqual(self.post("start").status_code,403)

    def test_management_right_is_rechecked_before_writing(self):
        from django.core.exceptions import PermissionDenied
        from pool_service.site_widgets import save_widget
        initial = {"name": "Original", **self.options, "revision": revision(self.connection)}
        form = WidgetForm(initial)
        self.assertTrue(form.is_valid())
        with self.assertRaises(PermissionDenied):
            save_widget(self.org, form, actor=self.user, connection_id=self.connection.pk)
        self.connection.refresh_from_db()
        self.assertNotEqual(self.connection.name, "Original")

    def test_settings_installers_and_permissions(self):
        self.client.force_login(self.user)
        url=reverse("site_widget_settings", args=[self.connection.pk])+f"?org_id={self.org.pk}"
        self.assertEqual(self.client.get(url).status_code,403)
        OrganizationAccess.objects.filter(user=self.user,organization=self.org).update(role="owner")
        CommunicationAccess.objects.filter(user=self.user, organization=self.org).update(can_manage_channels=True)
        self.assertContains(self.client.get(url), "Скачать плагин WordPress")
        create=reverse("site_widget_new")+f"?org_id={self.org.pk}"
        data={**self.options, "origin":"second.example", "name":"Second", "enabled":"on"}
        self.assertEqual(self.client.post(create,data).status_code,302)
        self.assertContains(self.client.post(create,data),"уже есть консультант")
        self.assertEqual(self.client.post(url,{**data, "revision":"old"}).status_code,200)
        self.assertTrue(self.connection.settings["site_widget"]["enabled"])
        edited=self.client.post(url,{**self.options,"max_url":"https://max.ru/test_bot","enabled":"on","name":"Example","revision":revision(self.connection)})
        self.assertEqual(edited.status_code,302)
        self.assertIn("https://max.ru/test_bot",self.client.get(self.url,HTTP_ORIGIN=self.origin).json()["html"])
        for cms in ("wordpress","opencart"):
            download=reverse("site_widget_download",args=[self.connection.pk,cms])+f"?org_id={self.org.pk}"
            response=self.client.get(download)
            self.assertEqual(response.status_code,200)
            with ZipFile(BytesIO(b"".join(response.streaming_content))) as zipped:
                source="\n".join(zipped.read(n).decode() for n in zipped.namelist())
                self.assertIn(str(self.connection.public_id),source)
                self.assertNotIn("Bearer",source)
        other=Organization.objects.create(name="Other tenant")
        channel=CommunicationChannel.objects.create(organization=other,kind="website",name="Other")
        con=ChannelConnection.objects.create(channel=channel,name="Their site",external_id="their")
        foreign=reverse("site_widget_settings",args=[con.pk])+f"?org_id={self.org.pk}"
        self.assertEqual(self.client.get(foreign).status_code,404)
        self.assertEqual(self.client.post(foreign,data).status_code,404)
        self.assertFalse(WidgetForm({**data,"max_url":"https://not-max.example/user"}).is_valid())
