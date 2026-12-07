"""Approved product categories and immutable photos for newly created 1C items."""
import base64
import hashlib
import ipaddress
import json
import time
from io import BytesIO
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from django.db import transaction
from django.utils import timezone
from PIL import Image

from pool_service.onec_draft_models import OneCDraftRequest, OneCWriteFence
from .onec_write_connection import (
    AccessDenied, FreshWriter, ITEMS, TransportFailure, WriteError, article_key,
    fingerprint, guid, integration_config, reference_filter, text_filter,
)

CATEGORIES = "Catalog_КатегорииНоменклатуры"
FILES = "Catalog_НоменклатураПрисоединенныеФайлы"
EMPTY = "00000000-0000-0000-0000-000000000000"
MAX_PHOTO = 256 * 1024
PHOTO_FIELDS = {"ФайлКартинки_Key": "Edm.Guid", "DataVersion": "Edm.String"}
CATEGORY_FIELDS = {"Description": "Edm.String", "IsFolder": "Edm.Boolean",
                   "ТипНоменклатурыПоУмолчанию": "Edm.String"}
FILE_FIELDS = {"Description": "Edm.String", "ВладелецФайла_Key": "Edm.Guid",
               "Расширение": "Edm.String", "Размер": "Edm.Int64",
               "ТипХраненияФайла": "Edm.String", "ФайлХранилище_Type": "Edm.String",
               "ФайлХранилище_Base64Data": "Edm.Binary"}


def _schema(writer, entity, fields):
    types = writer.schema(entity, ["Ref_Key", "DeletionMark", *fields]).field_types
    if any(types.get(k) != v for k, v in fields.items()):
        raise WriteError("Схема категории или фотографии 1С отличается от поддерживаемой.")


def validate_photo_url(value):
    # The shared downloader additionally pins a public DNS address and enforces TLS,
    # body/time/pixel limits. No 1C credentials or user cookies are sent to this host.
    from pool_service.avito_services_media import _parse_url, _public_ip
    try:
        _parts, host, _port = _parse_url(value)
        if urlsplit(value).scheme != "https":
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            if not _public_ip(host):
                raise ValueError
    except ValueError:
        raise WriteError("Для фото нужна прямая общедоступная HTTPS-ссылка на JPEG, PNG или WebP.") from None


def _download_photo(url):
    from pool_service.avito_services_media import _download, _image
    validate_photo_url(url)
    try:
        raw, _size = _image(_download(url, time.monotonic() + 10))
        with Image.open(BytesIO(raw)) as image:
            image.thumbnail((1200, 1200))
            for quality in (85, 70, 55):
                output = BytesIO()
                image.save(output, "JPEG", quality=quality)
                encoded = output.getvalue()
                if len(encoded) <= MAX_PHOTO:
                    return {"base64": base64.b64encode(encoded).decode("ascii"),
                            "sha256": hashlib.sha256(encoded).hexdigest(), "bytes": len(encoded)}
    except (ValueError, OSError):
        raise WriteError("Не удалось получить безопасное фото товара. Укажите прямую HTTPS-ссылку на JPEG, PNG или WebP.") from None
    raise WriteError("Фото слишком большое. Укажите изображение меньшего размера.")


def _photo(row, source, *, prepare=False):
    key = article_key(source["article"])
    photos = (row.document_snapshot or {}).get("nomenclature_photos", {})
    if key not in photos:
        if not prepare:
            raise WriteError("Подтверждённое фото недоступно. Запись остановлена.")
        photo = _download_photo(source["photo_url"])
        with transaction.atomic():
            locked = OneCDraftRequest.objects.select_for_update().get(pk=row.pk)
            if locked.intent != row.intent or locked.approved_at:
                raise WriteError("Запрос карточки изменился или уже подтверждён.")
            snapshot = locked.document_snapshot or {"nomenclature_photos": {}}
            snapshot["nomenclature_photos"].setdefault(key, photo)
            locked.document_snapshot = snapshot
            locked.save(update_fields=["document_snapshot"])
            row.document_snapshot = snapshot
        photos = snapshot["nomenclature_photos"]
    result = photos[key]
    try:
        if len(result["base64"]) > (MAX_PHOTO + 2) // 3 * 4:
            raise ValueError
        binary = base64.b64decode(result["base64"], validate=True)
        if not binary or len(binary) != result["bytes"] or hashlib.sha256(binary).hexdigest() != result["sha256"]:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise WriteError("Сохранённое фото не совпадает с подготовленным. Запись остановлена.") from None
    return result


def _category(writer, name):
    _schema(writer, CATEGORIES, CATEGORY_FIELDS)
    return writer.active(CATEGORIES, list(CATEGORY_FIELDS), text_filter("Description", name), folder=False)


def review_enrichment(row, writer, source):
    if row.chat_identity_id and source.get("item_type", "Запас") == "Запас":
        if not source.get("category") or not source.get("photo_url"):
            raise WriteError("Для нового товара укажите товарную category и photo_url. Сначала подберите категорию в list_nomenclature_categories и фото именно этого артикула у производителя или поставщика.")
    result = {}
    if source.get("category"):
        _schema(writer, ITEMS, {"КатегорияНоменклатуры_Key": "Edm.Guid"})
        name = source["category"]
        current = _category(writer, name)
        if len(name) > writer.text_limits(CATEGORIES).get("Description", 200):
            raise WriteError("Название категории длиннее допустимого в 1С.")
        item_type = source.get("item_type", "Запас")
        if current and current["ТипНоменклатурыПоУмолчанию"] not in ("", item_type):
            raise WriteError("Тип выбранной категории не подходит товару.")
        result["category"] = {"name": name, "action": "exists" if current else "create",
                              "ref_key": guid(current["Ref_Key"]) if current else "",
                              "item_type": current["ТипНоменклатурыПоУмолчанию"] if current else item_type}
    if source.get("item_type", "Запас") == "Запас" and (row.chat_identity_id or source.get("category") or source.get("accounting_category")):
        from .onec_nomenclature_accounts import category_accounts
        name = source.get("accounting_category") or source.get("category")
        if not name:
            raise WriteError("Для нового товара выберите категорию с настроенными счетами учёта.")
        result["accounts"] = category_accounts(writer, name)
    if source.get("photo_url"):
        _schema(writer, ITEMS, PHOTO_FIELDS)
        _schema(writer, FILES, FILE_FIELDS)
        photo = _photo(row, source, prepare=True)
        result["photo"] = {"url": source["photo_url"], "sha256": photo["sha256"], "bytes": photo["bytes"], "format": "JPEG"}
    return result


def photo_previews(row, cards):
    photos = (row.document_snapshot or {}).get("nomenclature_photos", {})
    return [{"article": card["article"], "data": photos[article_key(card["article"])]["base64"]}
            for card in cards if card.get("photo") and article_key(card["article"]) in photos]


def list_categories(authenticated, arguments):
    from .onec_draft_intent import _fields, _text
    from .onec_write_requests import _check_actor
    from pool_service import onec_diagnostic as diagnostic
    _fields(arguments, (), ("query",))
    query = _text(arguments["query"], 100) if "query" in arguments else ""
    _check_actor(authenticated)
    writer = FreshWriter(integration_config())
    from .onec_nomenclature_accounts import ACCOUNT_FIELDS
    fields = ["Ref_Key", "Description", "Parent_Key", "ТипНоменклатурыПоУмолчанию", *ACCOUNT_FIELDS]
    writer.schema(CATEGORIES, fields + ["IsFolder", "DeletionMark"])
    where = "IsFolder eq false and DeletionMark eq false"
    if query:
        where += " and substringof('" + query.replace("'", "''") + "',Description)"
    raw, _ = writer._call("GET", CATEGORIES, query={"$select": ",".join(fields), "$filter": where,
                                                  "$orderby": "Description", "$top": "101"})
    try:
        rows, more = diagnostic._payload_page(raw)
        if any(not isinstance(r, dict) or not set(fields) <= r.keys() for r in rows):
            raise ValueError
        result = [{"ref_key": guid(r["Ref_Key"]), "name": r["Description"],
                   "parent_ref": r["Parent_Key"], "item_type": r["ТипНоменклатурыПоУмолчанию"],
                   "stock_accounts_ready": r["ТипНоменклатурыПоУмолчанию"] == "Запас" and all(r.get(f) and r[f] != EMPTY for f in ACCOUNT_FIELDS)} for r in rows[:100]]
    except (ValueError, diagnostic.OneCDiagnosticError):
        raise TransportFailure("Не удалось прочитать категории номенклатуры.") from None
    _check_actor(authenticated)
    return {"categories": result, "truncated": bool(more or len(rows) > 100)}


def _aux_token(writer, entity, identity):
    return "ncl:" + fingerprint(json.dumps([writer.config.base_url, entity, identity], ensure_ascii=False, sort_keys=True))[:60]


def _ensure_aux(row, writer, entity, identity, body, where, authenticated):
    """One durable claim per auxiliary object; unknown writes are only reconciled."""
    from .onec_write_requests import _authorize, _check_actor, _claim, _same_value
    token = _aux_token(writer, entity, identity)
    key = str(uuid5(NAMESPACE_URL, token))
    fence, fresh = _claim(row, token, key, authenticated, writer.config, auxiliary=True)
    if fence.mismatch:
        raise WriteError("Ранее записанная категория или фотография требует сверки.")
    if not fresh and fence.request_id != row.pk and not fence.verified_at:
        raise WriteError("Для категории или фотографии есть непроверенная попытка. Завершите исходный запрос.")
    if fresh:
        try:
            if row.chat_identity_id:
                _check_actor(authenticated, row)
            if _authorize(row) != writer.config:
                raise AccessDenied("Подключение изменилось после подтверждения.")
            returned = writer.create(entity, {"Ref_Key": key, **body})
        except AccessDenied:
            OneCWriteFence.objects.filter(pk=token, verified_at__isnull=True).delete()
            raise
        if returned:
            fence.remote_key = returned
            OneCWriteFence.objects.filter(pk=token).update(remote_key=returned)
    remote = writer.active(entity, list(body), reference_filter("Ref_Key", str(fence.remote_key)))
    if not remote:
        remote = writer.active(entity, list(body), where)
    if not remote:
        raise TransportFailure("Категория или фотография ещё не подтверждена в 1С. Повторная отправка заблокирована.")
    types = writer.entities[entity].field_types
    def matches(field, value):
        if field == "ФайлХранилище_Base64Data":
            try:
                actual = remote[field]
                if not isinstance(actual, str):
                    return False
                actual = actual.translate(str.maketrans("", "", " \r\n\t"))
                return base64.b64decode(actual, validate=True) == base64.b64decode(value, validate=True)
            except ValueError:
                return False
        return _same_value(writer, types[field], remote.get(field), value)
    if not all(matches(k, v) for k, v in body.items()):
        OneCWriteFence.objects.filter(pk=token).update(mismatch=True)
        raise WriteError("Категория или фото в 1С отличается от согласованного состава.")
    OneCWriteFence.objects.filter(pk=token, mismatch=False).update(verified_at=timezone.now(), remote_key=guid(remote["Ref_Key"]))
    fence.refresh_from_db()
    if fence.mismatch or not fence.verified_at:
        raise WriteError("Категория или фотография требует сверки.")
    return guid(remote["Ref_Key"])


def ensure_category(row, writer, approved, authenticated):
    plan = approved.get("category")
    if not plan:
        return None
    current = _category(writer, plan["name"])
    body = {"Description": plan["name"], "IsFolder": False, "ТипНоменклатурыПоУмолчанию": plan["item_type"]}
    if plan["action"] == "create" and approved.get("accounts"):
        body.update(approved["accounts"]["values"])
        if current:
            current = writer.active(CATEGORIES, list(body), text_filter("Description", plan["name"]), folder=False)
    identity = {"category": article_key(plan["name"])}
    fence = OneCWriteFence.objects.filter(pk=_aux_token(writer, CATEGORIES, identity)).first()
    if current and (not fence or fence.verified_at):
        if (any(current.get(k) != v for k, v in body.items()) or (fence and fence.mismatch)
                or (plan["ref_key"] and guid(current["Ref_Key"]) != plan["ref_key"])):
            raise WriteError("Категория изменилась после подтверждения.")
        return guid(current["Ref_Key"])
    if plan["action"] != "create":
        raise WriteError("Подтверждённая категория недоступна.")
    return _ensure_aux(row, writer, CATEGORIES, identity, body, text_filter("Description", plan["name"]), authenticated)


def check_photo(row, writer, source, approved):
    if not approved.get("photo"):
        return
    _schema(writer, ITEMS, PHOTO_FIELDS)
    _schema(writer, FILES, FILE_FIELDS)
    photo = _photo(row, source)
    if any(photo[k] != approved["photo"][k] for k in ("sha256", "bytes")):
        raise WriteError("Фото изменилось после подтверждения.")


def finish_photo(row, writer, source, approved, receipt, authenticated):
    if not (approved.get("photo") or approved.get("category")):
        return receipt
    from .onec_write_requests import _claim, _fence_key
    item_key = receipt["ref_key"]
    item_fence = OneCWriteFence.objects.filter(pk=_fence_key(writer, ITEMS, {"article": source["article"]}), request=row,
                                             remote_key=item_key, verified_at__isnull=False, mismatch=False).first()
    if not item_fence:
        # Finding an existing article never grants permission to alter its photo.
        return {**receipt, "enrichment_status": "existing_item_unchanged", "photo_status": "existing_item_unchanged"}
    if not approved.get("photo"):
        return receipt
    photo = _photo(row, source)
    check_photo(row, writer, source, approved)
    fields = ["ФайлКартинки_Key", "DataVersion"]
    remote = writer.active(ITEMS, fields, reference_filter("Ref_Key", item_key), folder=False)
    if not remote:
        raise WriteError("Созданная карточка недоступна для добавления фото.")
    name = "MCP-" + photo["sha256"][:32] + ".jpg"
    identity = {"owner": item_key, "photo": photo["sha256"]}
    file_fence = OneCWriteFence.objects.filter(pk=_aux_token(writer, FILES, identity)).first()
    if remote["ФайлКартинки_Key"] != EMPTY and (not file_fence or guid(remote["ФайлКартинки_Key"]) != str(file_fence.remote_key)):
        raise WriteError("У товара уже установлено другое фото. Оно не изменено.")
    body = {"Description": name, "ВладелецФайла_Key": item_key, "Расширение": "jpg", "Размер": photo["bytes"],
            "ТипХраненияФайла": "ВИнформационнойБазе", "ФайлХранилище_Type": "application/octet-stream",
            "ФайлХранилище_Base64Data": photo["base64"]}
    where = reference_filter("ВладелецФайла_Key", item_key) + " and " + text_filter("Description", name)
    file_key = _ensure_aux(row, writer, FILES, identity, body, where, authenticated)
    token = _aux_token(writer, "main_photo", {"item": item_key})
    fence, fresh = _claim(row, token, file_key, authenticated, writer.config, auxiliary=True)
    if fence.mismatch or str(fence.remote_key) != file_key:
        raise WriteError("Привязка основного фото требует сверки исходного запроса.")
    if fresh and remote["ФайлКартинки_Key"] == EMPTY:
        try:
            writer.set_item_photo(item_key, file_key, remote["DataVersion"])
        except AccessDenied:
            OneCWriteFence.objects.filter(pk=token, verified_at__isnull=True).delete()
            raise
    observed = writer.active(ITEMS, ["ФайлКартинки_Key"], reference_filter("Ref_Key", item_key), folder=False)
    if not observed or observed["ФайлКартинки_Key"] != file_key:
        raise TransportFailure("Товар и файл созданы, но основное фото пока не подтверждено. Повторная запись заблокирована; сверяйте этот же запрос.")
    OneCWriteFence.objects.filter(pk=token, mismatch=False).update(verified_at=timezone.now())
    return {**receipt, "photo_status": "verified", "photo_ref_key": file_key, "photo_sha256": photo["sha256"]}
