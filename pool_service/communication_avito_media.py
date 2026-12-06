"""Recover an inbound Services photo by its original message ID, then serve privately."""

import re
import warnings
from http.client import HTTPException, HTTPSConnection
from tempfile import SpooledTemporaryFile
from time import monotonic
from urllib.parse import quote, urlsplit

from django.core.files import File
from django.db import transaction
from django.views.decorators.debug import sensitive_variables
from PIL import Image, UnidentifiedImageError

from .communication_avito import AvitoError, _json_list_request, _provider_root, _provider_timestamp, access_token, authorized_account_id
from .communication_models import ChannelConnection, Conversation, ConversationMessage, MessageAttachment


MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
IMAGE_TYPES = {"JPEG": ("image/jpeg", ".jpg"), "PNG": ("image/png", ".png"),
               "WEBP": ("image/webp", ".webp"), "GIF": ("image/gif", ".gif")}


def _snapshot(message):
    conversation = message.conversation
    connection = conversation.connection
    if (
        connection.pk != 4 or str(connection.external_id) != "446312402"
        or connection.channel.kind != "avito" or not connection.is_active or not connection.channel.is_active
        or connection.channel.organization_id != conversation.organization_id
        or message.direction != "in" or message.body != "[image]" or not message.external_id
        or not conversation.participant_external_id or not conversation.external_id
    ):
        raise AvitoError("avito_image_binding_invalid")
    if message.intake_scope:
        from .services.crm_inbox import source_scope
        if message.intake_scope != source_scope("message", message, connection):
            raise AvitoError("avito_image_binding_changed")
    credential = getattr(connection, "avito_credential", None)
    credentials = (credential.client_id_encrypted, credential.client_secret_encrypted) if credential else None
    return (conversation.pk, conversation.organization_id, connection.pk, connection.channel_id,
            connection.api_token_hash, conversation.external_id, conversation.participant_external_id,
            message.external_id, message.intake_occurred_at, credentials)


def image_url(value):
    """Only a provider CDN link; no credentials, redirects or arbitrary URL input."""
    if (not isinstance(value, str) or not 1 <= len(value) <= 8192
            or any(ord(char) < 33 or ord(char) > 126 for char in value) or "\\" in value):
        raise AvitoError("avito_image_url_invalid")
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        if (parts.scheme != "https" or parts.username or parts.password or "@" in parts.netloc
                or parts.port not in (None, 443) or parts.fragment
                or not any(host == root or host.endswith("." + root) for root in ("avito.ru", "avito.st"))):
            raise ValueError
    except ValueError:
        raise AvitoError("avito_image_url_invalid") from None
    return host, (parts.path or "/") + ("?" + parts.query if parts.query else "")


@sensitive_variables("token", "rows", "item", "sizes")
def _remote_image(message):
    conversation = message.conversation
    connection = conversation.connection
    if authorized_account_id(connection) != str(connection.external_id):
        raise AvitoError("provider_account_mismatch")
    token = access_token(connection)
    account, chat = quote(str(connection.external_id), safe=""), quote(conversation.external_id, safe="")
    deadline = monotonic() + 25
    # This is a bounded read of this chat, never a sync or a mark-as-read call.
    for offset in range(0, 300, 100):
        if monotonic() >= deadline:
            break
        rows = _json_list_request(
            f"{_provider_root()}/messenger/v3/accounts/{account}/chats/{chat}/messages/?limit=100&offset={offset}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}, timeout=8,
        )
        for item in rows[:100]:
            if not isinstance(item, dict) or item.get("id") != message.external_id:
                continue
            if (item.get("type") != "image" or item.get("direction") != "in"
                    or str(item.get("author_id")) != conversation.participant_external_id):
                raise AvitoError("avito_image_message_mismatch")
            if message.intake_occurred_at:
                occurred = _provider_timestamp(item.get("created"))
                if occurred is None or occurred != message.intake_occurred_at:
                    raise AvitoError("avito_image_message_mismatch")
            content = item.get("content")
            image = content.get("image") if isinstance(content, dict) else None
            sizes = image.get("sizes") if isinstance(image, dict) else None
            candidates = []
            if isinstance(sizes, dict):
                for size, url in list(sizes.items())[:20]:
                    if not isinstance(size, str) or not re.fullmatch(r"\d{1,5}x\d{1,5}", size):
                        continue
                    width, height = map(int, size.split("x"))
                    if not 0 < width * height <= MAX_IMAGE_PIXELS:
                        continue
                    try:
                        image_url(url)
                    except AvitoError:
                        continue
                    candidates.append((width * height, url))
            if not candidates:
                raise AvitoError("avito_image_unavailable")
            return max(candidates)[1]
        if len(rows) < 100:
            break
    raise AvitoError("avito_image_not_in_recent_history")


@sensitive_variables("url", "target", "chunk")
def _download_image(url, destination):
    host, target = image_url(url)
    connection = HTTPSConnection(host, timeout=8)
    deadline = monotonic() + 20
    try:
        # Avito API authorization is deliberately never sent to the image host.
        connection.request("GET", target, headers={"Accept-Encoding": "identity"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise AvitoError("avito_image_unavailable")
            length = response.getheader("Content-Length")
            if length and not 0 < int(length) <= MAX_IMAGE_BYTES:
                raise AvitoError("avito_image_size")
            size = 0
            while chunk := response.read1(65536):
                size += len(chunk)
                if size > MAX_IMAGE_BYTES:
                    raise AvitoError("avito_image_size")
                if monotonic() > deadline:
                    raise AvitoError("avito_image_unavailable")
                destination.write(chunk)
            if not size or length and size != int(length):
                raise AvitoError("avito_image_unavailable")
        destination.seek(0)
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(destination) as image:
                dimensions, image_format = image.size, image.format
                if image_format not in IMAGE_TYPES or not 0 < image.width * image.height <= MAX_IMAGE_PIXELS:
                    raise AvitoError("avito_image_invalid")
                image.verify()
        destination.seek(0)
        return size, *IMAGE_TYPES[image_format], dimensions
    except (OSError, HTTPException, ValueError, UnidentifiedImageError,
            Image.DecompressionBombWarning, Image.DecompressionBombError):
        raise AvitoError("avito_image_unavailable") from None
    finally:
        connection.close()


@sensitive_variables("url")
def cache_incoming_image(message):
    """No provider URL is persisted or exposed to the browser. No messages are sent."""
    snapshot = _snapshot(message)
    existing = message.attachments.filter(content_type__in=[value[0] for value in IMAGE_TYPES.values()]).first()
    if existing and existing.original:
        return existing
    url = _remote_image(message)
    with SpooledTemporaryFile(max_size=1024 * 1024) as buffer:
        size, content_type, suffix, dimensions = _download_image(url, buffer)
        with transaction.atomic():
            connection = ChannelConnection.objects.select_for_update().select_related("channel").get(pk=message.conversation.connection_id)
            conversation = Conversation.objects.select_for_update().get(pk=message.conversation_id)
            current = ConversationMessage.objects.select_for_update().get(pk=message.pk)
            if conversation.connection_id != connection.pk or current.conversation_id != conversation.pk:
                raise AvitoError("avito_image_binding_changed")
            conversation.connection = connection
            current.conversation = conversation
            if _snapshot(current) != snapshot:
                raise AvitoError("avito_image_binding_changed")
            existing = current.attachments.filter(content_type__in=[value[0] for value in IMAGE_TYPES.values()]).first()
            if existing and existing.original:
                return existing
            attachment = MessageAttachment(message=current, original_name="Фото Авито" + suffix,
                content_type=content_type, original_size=size, width=dimensions[0], height=dimensions[1])
            attachment.original.save("avito-" + str(current.pk) + suffix, File(buffer), save=False)
            attachment.save()
            return attachment
