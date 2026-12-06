from io import BytesIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from pool_service.communication_avito import AvitoError
from pool_service.communication_avito_media import MAX_IMAGE_BYTES, _download_image, image_url
from pool_service.communication_models import (
    ChannelConnection, CommunicationAccess, CommunicationChannel, Conversation, ConversationMessage, MessageAttachment,
)
from pool_service.models import Organization, OrganizationAccess


def photo_bytes():
    buffer = BytesIO()
    Image.new("RGB", (40, 30), "blue").save(buffer, "PNG")
    return buffer.getvalue()


def cdn_response(data=None, *, status=200, length=None):
    response = MagicMock()
    response.__enter__.return_value = response
    response.status = status
    response.getheader.side_effect = lambda name: str(length) if name == "Content-Length" and length is not None else None
    response.read1.side_effect = [photo_bytes() if data is None else data, b""]
    return response


class AvitoImageUrlTests(SimpleTestCase):
    def test_only_https_provider_hosts_without_userinfo_or_redirects(self):
        self.assertEqual(image_url("https://img.k.avito.ru/chat/photo.jpg?size=large"),
                         ("img.k.avito.ru", "/chat/photo.jpg?size=large"))
        for value in ("http://img.k.avito.ru/a", "https://avito.ru.evil.invalid/a", "https://127.0.0.1/a",
                      "https://avito.ru@127.0.0.1/a", "https://user@img.k.avito.ru/a",
                      "https://img.k.avito.ru:8443/a", "https://img.k.avito.ru/a#fragment",
                      "https://img.k.avito.ru/\r\nX:1", "https://img.k.avito.ru\\@evil.invalid/a", None):
            with self.subTest(value=value), self.assertRaises(AvitoError):
                image_url(value)

    @patch("pool_service.communication_avito_media.HTTPSConnection")
    def test_redirect_invalid_file_and_oversize_are_not_cached(self, http):
        for response in (cdn_response(status=302), cdn_response(b"<svg></svg>"),
                         cdn_response(length=MAX_IMAGE_BYTES + 1), cdn_response(length=1)):
            http.return_value.getresponse.return_value = response
            with BytesIO() as destination, self.assertRaises(AvitoError):
                _download_image("https://img.k.avito.ru/chat/test", destination)
        self.assertTrue(http.return_value.close.called)


@override_settings(COMMUNICATION_CLIENT_ENRICHMENT_ENABLED=False)
class AvitoChatImageTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Synthetic image organization")
        self.user = get_user_model().objects.create_user("synthetic-photo-reader")
        OrganizationAccess.objects.create(user=self.user, organization=self.org, role="manager")
        CommunicationAccess.objects.update_or_create(user=self.user, organization=self.org,
            defaults={"can_view_conversations": True})
        self.channel = CommunicationChannel.objects.create(organization=self.org, kind="avito", name="Services")
        self.connection = ChannelConnection.objects.create(pk=4, channel=self.channel, external_id="446312402", name="Services")
        self.conversation = Conversation.objects.create(organization=self.org, connection=self.connection,
            external_id="synthetic-chat", participant_external_id="123", participant_name="Synthetic customer")
        self.message = ConversationMessage.objects.create(conversation=self.conversation, direction="in",
            external_id="synthetic-image", body="[image]")
        self.url = reverse("communication_avito_image", args=[self.message.pk])
        self.client.force_login(self.user)
        self.account = patch("pool_service.communication_avito_media.authorized_account_id", return_value="446312402").start()
        self.token = patch("pool_service.communication_avito_media.access_token", return_value="synthetic-api-token").start()
        self.rows = patch("pool_service.communication_avito_media._json_list_request", return_value=[{
            "id": self.message.external_id, "type": "image", "direction": "in", "author_id": 123,
            "content": {"image": {"sizes": {"40x30": "https://img.k.avito.ru/chat/synthetic.png",
                                               "20x15": "https://img.k.avito.ru/chat/thumbnail.png"}}},
        }]).start()
        self.http = patch("pool_service.communication_avito_media.HTTPSConnection").start()
        self.http.return_value.getresponse.return_value = cdn_response()
        self.addCleanup(patch.stopall)

    def test_placeholder_is_a_scoped_photo_preview_in_initial_and_polled_history(self):
        context = {"selected": self.conversation, "selected_messages": [self.message], "communication_org_id": self.org.pk}
        html = render_to_string("pool_service/communications/_dialog_messages.html", context)
        self.assertNotIn("[image]", html)
        self.assertIn(self.url + "?org_id=" + str(self.org.pk) + "&amp;inline=1", html)
        self.assertIn("data-conversation-photo", html)
        self.rows.assert_not_called()  # Rendering never waits for the provider.

    def test_existing_placeholder_photo_is_cached_once_and_served_inline_or_downloaded(self):
        response = self.client.get(self.url, {"org_id": self.org.pk, "inline": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), photo_bytes())
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertIn("inline", response["Content-Disposition"])
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        attachment = MessageAttachment.objects.get(message=self.message)
        self.assertEqual((attachment.width, attachment.height), (40, 30))
        self.http.return_value.request.assert_called_once_with("GET", "/chat/synthetic.png", headers={"Accept-Encoding": "identity"})
        url = self.rows.call_args.args[0]
        self.assertIn("/accounts/446312402/chats/synthetic-chat/messages/", url)
        self.assertNotIn("/read", url)
        self.rows.reset_mock()
        response = self.client.get(self.url, {"org_id": self.org.pk})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response["Content-Disposition"])
        response.close()
        self.rows.assert_not_called()
        self.assertEqual(MessageAttachment.objects.filter(message=self.message).count(), 1)
        self.assertEqual(ConversationMessage.objects.count(), 1)

    def test_access_denied_and_other_org_fail_before_network(self):
        other = Organization.objects.create(name="Synthetic other image organization")
        self.assertEqual(self.client.get(self.url, {"org_id": other.pk}).status_code, 403)
        self.conversation.organization = other
        self.conversation.save(update_fields=["organization"])
        self.assertEqual(self.client.get(self.url, {"org_id": self.org.pk}).status_code, 404)
        self.rows.assert_not_called()
        self.http.assert_not_called()

    def test_wrong_account_inactive_connection_and_changed_scope_do_not_fetch(self):
        for field, value in (("external_id", "999"), ("is_active", False)):
            with self.subTest(field=field):
                ChannelConnection.objects.filter(pk=4).update(**{field: value})
                self.assertEqual(self.client.get(self.url).status_code, 502)
                ChannelConnection.objects.filter(pk=4).update(external_id="446312402", is_active=True)
        self.message.intake_scope = {"account": "999"}
        self.message.save(update_fields=["intake_scope"])
        self.assertEqual(self.client.get(self.url).status_code, 502)
        self.rows.assert_not_called()

    def test_mismatch_and_missing_photo_do_not_attach_another_messages_image(self):
        for field, value in (("author_id", 999), ("direction", "out"), ("id", "another-image")):
            row = self.rows.return_value[0].copy()
            row[field] = value
            with self.subTest(field=field), patch("pool_service.communication_avito_media._json_list_request", return_value=[row]):
                self.assertEqual(self.client.get(self.url).status_code, 502)
        self.http.assert_not_called()
        self.assertFalse(MessageAttachment.objects.exists())

    def test_rebinding_during_download_does_not_save_media(self):
        def rebind():
            self.conversation.participant_external_id = "other"
            self.conversation.save(update_fields=["participant_external_id"])
            return cdn_response()
        self.http.return_value.getresponse.side_effect = rebind
        self.assertEqual(self.client.get(self.url).status_code, 502)
        self.assertFalse(MessageAttachment.objects.exists())

    def test_bounded_history_search_can_find_a_message_on_the_next_page(self):
        self.rows.side_effect = [[{"id": "other"}] * 100, self.rows.return_value]
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        response.close()
        self.assertEqual(self.rows.call_count, 2)
        self.assertIn("offset=100", self.rows.call_args.args[0])

    def test_move_to_another_connection_during_download_is_rejected(self):
        other = ChannelConnection.objects.create(channel=self.channel, external_id="999", name="Other account")
        def rebind():
            Conversation.objects.filter(pk=self.conversation.pk).update(connection=other)
            return cdn_response()
        self.http.return_value.getresponse.side_effect = rebind
        self.assertEqual(self.client.get(self.url).status_code, 502)
        self.assertFalse(MessageAttachment.objects.exists())

    def test_move_message_to_another_dialog_during_download_is_rejected(self):
        other = Conversation.objects.create(organization=self.org, connection=self.connection,
            external_id="another-chat", participant_external_id="123")
        def rebind():
            ConversationMessage.objects.filter(pk=self.message.pk).update(conversation=other)
            return cdn_response()
        self.http.return_value.getresponse.side_effect = rebind
        self.assertEqual(self.client.get(self.url).status_code, 502)
        self.assertFalse(MessageAttachment.objects.exists())

    def test_permission_revoked_during_download_prevents_serving_bytes(self):
        def revoke():
            CommunicationAccess.objects.filter(user=self.user, organization=self.org).update(can_view_conversations=False)
            return cdn_response()
        self.http.return_value.getresponse.side_effect = revoke
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_employee_disabled_during_download_prevents_serving_bytes(self):
        def disable():
            get_user_model().objects.filter(pk=self.user.pk).update(is_active=False)
            return cdn_response()
        self.http.return_value.getresponse.side_effect = disable
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_outgoing_images_and_goods_account_are_not_changed(self):
        self.message.direction = "out"
        self.message.save(update_fields=["direction"])
        self.assertEqual(self.client.get(self.url).status_code, 404)
        goods = ChannelConnection.objects.create(pk=1, channel=self.channel, external_id="100", name="Goods")
        self.conversation.connection = goods
        self.conversation.save(update_fields=["connection"])
        self.message.direction = "in"
        self.message.save(update_fields=["direction"])
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertFalse(self.message.is_avito_image)
        self.rows.assert_not_called()
