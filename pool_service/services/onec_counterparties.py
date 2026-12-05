"""Confirmed creation of Russian business counterparties in the existing Fresh workflow."""
import json
import re
import uuid

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from pool_service.onec_draft_models import OneCWriteFence
from . import onec_draft_requests as drafts
from . import onec_write_requests as writes
from .onec_draft_intent import InvalidIntent, _fields, _text
from .onec_write_connection import (
    FreshWriter, TransportFailure, WriteError, binding_key, guid, integration_config,
    reference_filter, text_filter,
)
from .onec_write_documents import complex_fields

PARTIES = "Catalog_Контрагенты"
COUNTRIES = "Catalog_СтраныМира"
CONTACT_KINDS = "Catalog_ВидыКонтактнойИнформации"
LEGAL = "ЮридическоеЛицо"
IP = "ИндивидуальныйПредприниматель"
CONTACTS = {
    "legal_address": ("ЮрАдресКонтрагента", "Адрес"),
    "phone": ("ТелефонКонтрагента", "Телефон"),
    "email": ("EmailКонтрагента", "АдресЭлектроннойПочты"),
}
HEADER_TYPES = {
    **{key: "Edm.String" for key in ("Description", "НаименованиеПолное", "ВидКонтрагента",
        "ЮридическоеФизическоеЛицо", "ИНН", "КПП", "РегистрационныйНомер", "ФИО",
        "НомерТелефонаДляПоиска", "АдресЭПДляПоиска")},
    **{key: "Edm.Boolean" for key in ("IsFolder", "Недействителен", "Покупатель", "Поставщик",
        "ВестиРасчетыПоДоговорам", "ВестиРасчетыПоДокументам", "ВестиРасчетыПоЗаказам")},
    "СтранаРегистрации_Key": "Edm.Guid",
}
CONTACT_TYPES = {
    **{key: "Edm.String" for key in ("Тип", "Представление", "Значение", "НомерТелефона", "АдресЭП")},
    "Вид_Key": "Edm.Guid", "LineNumber": "Edm.Int64",
}
REQUIRED_BODY = {"Ref_Key", "Description", "НаименованиеПолное", "ВидКонтрагента",
    "ЮридическоеФизическоеЛицо", "ИНН", "КПП", "IsFolder", "Недействителен", "Покупатель",
    "Поставщик", "СтранаРегистрации_Key", "ВестиРасчетыПоДоговорам",
    "ВестиРасчетыПоДокументам", "ВестиРасчетыПоЗаказам", "КонтактнаяИнформация"}
READ_FIELDS = ["Code", "Description", "НаименованиеПолное", "ИНН", "КПП", "ВидКонтрагента",
               "Недействителен", "Покупатель", "Поставщик"]


def _inn(value, kind):
    length = 10 if kind == LEGAL else 12
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{" + str(length) + "}", value) or not int(value):
        raise InvalidIntent("ИНН организации должен содержать 10 цифр, ИП — 12 цифр.")
    digits = [int(x) for x in value]
    weights = [(2, 4, 10, 3, 5, 9, 4, 6, 8)] if length == 10 else [
        (7, 2, 4, 10, 3, 5, 9, 4, 6, 8), (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)]
    if any(sum(a*b for a, b in zip(digits, w)) % 11 % 10 != digits[len(w)] for w in weights):
        raise InvalidIntent("Не сходится контрольное число ИНН. Сверьте реквизиты с источником.")
    return value


def intent(arguments):
    _fields(arguments, ("name", "full_name", "party_type", "inn", "role", "legal_address", "source"),
            ("kpp", "ogrn", "person_name", "phone", "email"))
    kind = arguments["party_type"]
    if kind not in (LEGAL, IP) or arguments["role"] not in ("Покупатель", "Поставщик", "ПокупательИПоставщик"):
        raise InvalidIntent("Укажите тип: ЮридическоеЛицо или ИндивидуальныйПредприниматель, и роль контрагента.")
    out = {"kind": "counterparty", "party_type": kind, "role": arguments["role"],
           "inn": _inn(arguments["inn"], kind)}
    for key, maximum in (("name", 100), ("full_name", 250), ("legal_address", 500), ("source", 500)):
        out[key] = _text(arguments[key], maximum)
    kpp = arguments.get("kpp", "")
    if not isinstance(kpp, str):
        raise InvalidIntent("КПП передаётся строкой; для ИП пропустите поле или передайте пустую строку.")
    if kind == LEGAL:
        if not isinstance(kpp, str) or not re.fullmatch(r"[0-9]{4}[0-9A-Z]{2}[0-9]{3}", kpp) or kpp == "000000000":
            raise InvalidIntent("Для организации укажите КПП из 9 знаков из исходного документа.")
    elif kpp:
        raise InvalidIntent("У ИП нет КПП. Не подставляйте нули или КПП другой организации.")
    out["kpp"] = kpp
    if kind == IP:
        out["person_name"] = _text(arguments.get("person_name"), 150)
    elif "person_name" in arguments:
        raise InvalidIntent("ФИО предпринимателя заполняется только для ИП.")
    if "ogrn" in arguments:
        number = arguments["ogrn"]
        size, divisor = (13, 11) if kind == LEGAL else (15, 13)
        if (not isinstance(number, str) or not re.fullmatch(r"[0-9]{" + str(size) + "}", number)
                or not int(number) or int(number[:-1]) % divisor % 10 != int(number[-1])):
            raise InvalidIntent("Сверьте длину и контрольное число ОГРН/ОГРНИП с источником.")
        out["ogrn"] = number
    if "email" in arguments:
        email = _text(arguments["email"], 254)
        try:
            validate_email(email)
        except ValidationError:
            raise InvalidIntent("Проверьте адрес электронной почты.") from None
        out["email"] = email
    if "phone" in arguments:
        phone = _text(arguments["phone"], 80)
        if not re.fullmatch(r"\+?[0-9 ()-]+", phone) or not 7 <= len(re.sub(r"\D", "", phone)) <= 15:
            raise InvalidIntent("Укажите один телефон с кодом страны/города, без добавочного номера.")
        out["phone"] = phone
    return out


def _identity(source):
    return {"inn": source["inn"], "kpp": source["kpp"]}


def _lookup(writer, source, key=None):
    where = (reference_filter("Ref_Key", key) if key else
             text_filter("ИНН", source["inn"]) + " and " + text_filter("КПП", source["kpp"]))
    remote = writer.active(PARTIES, READ_FIELDS, where, folder=False)
    if remote:
        if (remote["ИНН"] != source["inn"] or remote["КПП"] != source["kpp"]
                or remote["ВидКонтрагента"] != source["party_type"] or remote["Недействителен"] is not False):
            raise WriteError("Найден контрагент с другими реквизитами, типом или недействующей карточкой. Нужна сверка.")
        for field in ("Покупатель", "Поставщик"):
            if field in source["role"] and remote[field] is not True:
                raise WriteError("Контрагент уже есть, но у него не установлена требуемая роль. Существующая карточка не изменялась.")
    return remote


def _receipt(remote, status):
    if not isinstance(remote.get("Code"), str) or not remote["Code"].strip():
        raise TransportFailure("1С пока не подтвердила код контрагента.")
    return {"status": status, "ref_key": guid(remote["Ref_Key"]), "code": remote["Code"],
            "name": remote["Description"], "inn": remote["ИНН"], "kpp": remote["КПП"],
            "document_counterparty": remote["ИНН"] + ("/" + remote["КПП"] if remote["КПП"] else "")}


def _contact(writer, source, field, index):
    name, kind = CONTACTS[field]
    where = text_filter("ИмяПредопределенногоВида", name) + " and " + text_filter("ИмяГруппы", "СправочникКонтрагенты")
    reference = writer.active(CONTACT_KINDS, ["Тип", "ИмяПредопределенногоВида", "ИмяГруппы"], where, folder=False)
    if (not reference or reference["Тип"] != kind or reference["ИмяПредопределенногоВида"] != name
            or reference["ИмяГруппы"] != "СправочникКонтрагенты"):
        raise WriteError("Не найден однозначный вид контактной информации контрагента: " + name)
    value = source[field]
    data = {"version": 4 if field != "email" else 5, "value": value, "type": kind}
    if field == "legal_address":
        # A supplied free-text address is not a verified GAR/FIAS address.
        data.update(Country="РОССИЯ", CountryCode="643", addressType="Административно-территориальный")
    contact = {"LineNumber": index, "Вид_Key": guid(reference["Ref_Key"]), "Тип": kind,
               "Представление": value, "Значение": json.dumps(data, ensure_ascii=False, separators=(",", ":"))}
    if field == "phone":
        contact["НомерТелефона"] = re.sub(r"\D", "", value)
    if field == "email":
        contact["АдресЭП"] = value
    return contact


def payload(writer, source):
    country = writer.active(COUNTRIES, ["Code", "КодАльфа2"], text_filter("Code", "643"))
    if not country or country["Code"] != "643" or country["КодАльфа2"] != "RU":
        raise WriteError("Не удалось однозначно определить страну регистрации Россия в 1С.")
    body = {"Description": source["name"], "НаименованиеПолное": source["full_name"],
        "ВидКонтрагента": source["party_type"],
        "ЮридическоеФизическоеЛицо": LEGAL if source["party_type"] == LEGAL else "ФизическоеЛицо",
        "ИНН": source["inn"], "КПП": source["kpp"], "IsFolder": False, "Недействителен": False,
        "Покупатель": "Покупатель" in source["role"], "Поставщик": "Поставщик" in source["role"],
        "СтранаРегистрации_Key": guid(country["Ref_Key"]),
        "ВестиРасчетыПоДоговорам": False, "ВестиРасчетыПоДокументам": True, "ВестиРасчетыПоЗаказам": True}
    for incoming, field in (("ogrn", "РегистрационныйНомер"), ("person_name", "ФИО"),
                            ("phone", "НомерТелефонаДляПоиска"), ("email", "АдресЭПДляПоиска")):
        if incoming in source:
            body[field] = re.sub(r"\D", "", source[incoming]) if incoming == "phone" else source[incoming]
    body["КонтактнаяИнформация"] = [_contact(writer, source, field, i+1)
        for i, field in enumerate(field for field in CONTACTS if field in source)]
    validate_payload(writer, {"Ref_Key": str(uuid.uuid4()), **body})
    return body


def validate_payload(writer, body):
    """The transport admits only the narrow, typed creation payload."""
    if not REQUIRED_BODY <= body.keys() <= REQUIRED_BODY | set(HEADER_TYPES):
        raise WriteError("Недопустимый набор реквизитов нового контрагента.")
    schema = writer.schema(PARTIES, body)
    if body["IsFolder"] is not False or body["Недействителен"] is not False:
        raise WriteError("Можно создать только действующую карточку контрагента.")
    guid(body["Ref_Key"])
    limits = writer.text_limits(PARTIES)
    for field, value in body.items():
        expected = "Edm.Guid" if field == "Ref_Key" else HEADER_TYPES.get(field)
        if expected:
            if schema.field_types[field] != expected:
                raise WriteError("Тип реквизита контрагента не соответствует опубликованной схеме.")
            if expected == "Edm.String" and (not isinstance(value, str) or len(value) > limits.get(field, 2000)):
                raise WriteError("Реквизит контрагента длиннее допустимого в 1С: " + field)
            if expected == "Edm.Boolean" and type(value) is not bool:
                raise WriteError("Неверный логический реквизит контрагента.")
            if expected == "Edm.Guid":
                guid(value)
    columns = complex_fields(writer, schema.field_types["КонтактнаяИнформация"])
    contacts = body["КонтактнаяИнформация"]
    if not isinstance(contacts, list) or not 1 <= len(contacts) <= 3:
        raise WriteError("Нужен юридический адрес и не более одного телефона и email.")
    for contact in contacts:
        if (not isinstance(contact, dict) or not {"LineNumber", "Вид_Key", "Тип", "Представление", "Значение"} <= contact.keys() <= CONTACT_TYPES.keys()
                or any(columns.get(k) != CONTACT_TYPES[k] for k in contact)):
            raise WriteError("Состав контактной информации не соответствует схеме 1С.")


def prepare(authenticated, arguments):
    from .onec_chat_identity import ChatActor
    if not isinstance(authenticated, ChatActor):
        raise drafts.DraftUnavailable
    row = writes._new_request(authenticated, intent(arguments))
    writer = FreshWriter(integration_config())
    existing = _lookup(writer, row.intent)
    token = writes._fence_key(writer, PARTIES, _identity(row.intent))
    prior = OneCWriteFence.objects.filter(pk=token).first()
    if prior and (prior.mismatch or not prior.verified_at):
        raise WriteError("По этому ИНН/КПП есть неподтверждённая попытка. Сверьте исходный запрос.")
    plan = {"existing": guid(existing["Ref_Key"])} if existing else {"body": payload(writer, row.intent)}
    with transaction.atomic():
        writes._check_actor(authenticated, row)
        row.card_plan = [plan]
        row.approved_plan = writes._intent_digest(row.card_plan)
        row.approved_binding = binding_key(writer.config)
        row.save(update_fields=["card_plan", "approved_plan", "approved_binding"])
    return {"request_id": str(row.pk),
        "confirmation_digest": writes._intent_digest([writes.review_digest(row), row.approved_plan]),
        "counterparty": row.intent, "existing": _receipt(existing, "exists") if existing else None,
        "settlements": "По документам и заказам, без обязательного договора.",
        "contacts_verification": "Сохраняется и сверяется исходный текст контактов. Структурирование адреса/телефона, проверка ГАР/ФИАС и редактирование в штатной форме 1С не проверены.",
        "message": ("Контрагент уже есть. Его реквизиты не изменяются." if existing else
            "Покажите сотруднику реквизиты и источник. Создавайте карточку только после явного согласия в этом чате.")}


def _same_contacts(actual, expected):
    if not isinstance(actual, list) or len(actual) != len(expected):
        return False
    if any(not isinstance(item, dict) or not isinstance(item.get("Вид_Key"), str) for item in actual):
        return False
    by_kind = {item["Вид_Key"]: item for item in actual}
    if len(by_kind) != len(expected):
        return False
    for item in expected:
        remote = by_kind.get(item["Вид_Key"], {})
        for key, value in item.items():
            if key == "LineNumber":
                continue
            if key == "Значение":
                try:
                    parsed, wanted = json.loads(remote[key]), json.loads(value)
                    if not isinstance(parsed, dict) or any(parsed.get(k) != v for k, v in wanted.items()):
                        return False
                except (KeyError, TypeError, ValueError):
                    return False
            elif remote.get(key) != value:
                return False
    return True


def _verify(writer, row, fence, body, status):
    if fence.mismatch:
        raise WriteError("Предыдущая сверка выявила отличие реквизитов. Повторное создание заблокировано.")
    fields = list(dict.fromkeys([*READ_FIELDS, *body]))
    remote = writer.active(PARTIES, fields, reference_filter("Ref_Key", str(fence.remote_key)), folder=False)
    if not remote:
        found = _lookup(writer, row.intent)
        if found:
            remote = writer.active(PARTIES, fields, reference_filter("Ref_Key", found["Ref_Key"]), folder=False)
    if not remote:
        raise TransportFailure("Результат создания контрагента пока не подтверждён. Повторите тот же запрос для сверки.")
    matches = all(_same_contacts(remote.get(k), v) if k == "КонтактнаяИнформация" else
                  writes._same_value(writer, writer.entities[PARTIES].field_types[k], remote.get(k), v)
                  for k, v in body.items())
    if not matches:
        OneCWriteFence.objects.filter(pk=fence.pk).update(mismatch=True)
        raise WriteError("1С сохранила другие реквизиты контрагента. Повторное создание заблокировано.")
    receipt = _receipt(remote, status)
    OneCWriteFence.objects.filter(pk=fence.pk, mismatch=False).update(
        verified_at=timezone.now(), remote_key=receipt["ref_key"])
    fence.refresh_from_db()
    if fence.mismatch or not fence.verified_at:
        raise WriteError("По контрагенту есть несовпадение при одновременной проверке. Нужна сверка в 1С.")
    return receipt


def _execute(row, authenticated):
    writes._check_actor(authenticated, row)
    writer = FreshWriter(writes._authorize(row))
    source, plan = row.intent, row.card_plan[0]
    token = writes._fence_key(writer, PARTIES, _identity(source))
    fence = OneCWriteFence.objects.filter(pk=token).first()
    if fence and (fence.mismatch or (fence.request_id != row.pk and not fence.verified_at)):
        raise WriteError("По этому ИНН/КПП есть непроверенная попытка. Сверьте исходный запрос.")
    if plan.get("existing") or (fence and fence.request_id != row.pk):
        current = _lookup(writer, source, plan.get("existing") or str(fence.remote_key))
        if not current:
            raise WriteError("Ранее найденный контрагент недоступен. Повторное создание заблокировано.")
        return _receipt(current, "exists")
    body = payload(writer, source)
    if body != plan.get("body"):
        raise WriteError("Страна, виды контактов или реквизиты изменились после подтверждения. Подготовьте новый просмотр.")
    if fence:
        if fence.is_existing:
            current = _lookup(writer, source, str(fence.remote_key))
            if not current:
                raise WriteError("Найденная карточка больше недоступна.")
            return _receipt(current, "exists")
        return _verify(writer, row, fence, body, "verified")
    current = _lookup(writer, source)
    if current:
        return _receipt(current, "exists")
    key = str(uuid.uuid4())
    fence, fresh = writes._claim(row, token, key, authenticated, writer.config)
    if not fresh:
        return _execute(row, authenticated)
    # Check again under the permanent claim: external 1C users can create cards too.
    current = _lookup(writer, source)
    if current:
        OneCWriteFence.objects.filter(pk=fence.pk, mismatch=False).update(
            remote_key=guid(current["Ref_Key"]), is_existing=True, verified_at=timezone.now())
        fence.refresh_from_db()
        if fence.mismatch:
            raise WriteError("Одновременная проверка выявила конфликт. Сверьте исходный запрос.")
        return _receipt(current, "exists")
    writes._check_actor(authenticated, row)
    if writes._authorize(row) != writer.config:
        raise drafts.DraftUnavailable
    # Keep the claim even for denied/uncertain POSTs. A retry only reads this operation.
    returned = writer.create(PARTIES, {"Ref_Key": key, **body})
    if returned and returned != key:
        OneCWriteFence.objects.filter(pk=fence.pk).update(remote_key=returned)
        fence.remote_key = returned
    return _verify(writer, row, fence, body, "created")


def execute(row, authenticated):
    try:
        result = _execute(row, authenticated)
    except (WriteError, drafts.DraftUnavailable) as error:
        result = {"status": "unconfirmed", "message": str(error) or "Запрос больше не разрешён."}
    return {"results": [{"position": 1, **result}], "unattempted": 0}
