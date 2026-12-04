"""Resolve a trade currency from live 1C data, including a contract navigation."""
import re

from pool_service import onec_diagnostic as diagnostic
from pool_service.finance_imports.odata_crm_orders import _currency_codes

from .onec_write_connection import TransportFailure, WriteError, guid, reference_filter, text_filter


CURRENCY = "Catalog_Валюты"
CONTRACT = "Catalog_ДоговорыКонтрагентов"
CONTRACT_FIELDS = ["Ref_Key", "DeletionMark", "Owner", "Owner_Type", "Организация_Key",
                   "ВалютаРасчетов_Key", "Недействителен"]
CURRENCY_FIELDS = ["Ref_Key", "DeletionMark", "Code", "Description"]


def _qualified(writer, name):
    namespace, _, local = name.partition(".")
    return writer.edm_aliases.get(namespace, namespace) + "." + local


def _contract_schema(writer):
    schema = writer.schema(CONTRACT, CONTRACT_FIELDS)
    if schema.field_types["ВалютаРасчетов_Key"] != "Edm.Guid":
        raise WriteError("Ссылка валюты договора не соответствует ожидаемой схеме 1С.")
    navigation = writer.edm_navigations.get((schema.entity_type, "ВалютаРасчетов"))
    if navigation:
        target = writer.edm_ends.get((_qualified(writer, navigation[0]), navigation[1]))
        if not target or _qualified(writer, target) != "StandardODATA." + CURRENCY:
            raise WriteError("Вид валюты договора не соответствует ожидаемой схеме 1С.")


def _configured_ruble(writer, contract, hint, key):
    """Reuse the acknowledged source binding, not a live currency-card read.

    The existing helper checks the source URL, exact organization set, explicit
    RUB/GUID configuration and acknowledged coverage. Nothing comes from chat.
    It does not establish the currency card's current DeletionMark or Code.
    """
    codes = _currency_codes(writer.config)
    contract_key = guid(contract["ВалютаРасчетов_Key"])
    if not codes or not (hint == "643" or key in codes or contract_key in codes):
        return None
    if codes.get(contract_key) != "RUB":
        raise WriteError("Валюта договора отличается от подтверждённой рублёвой валюты подключения.")
    _contract_schema(writer)
    return {"Ref_Key": contract_key, "Code": "643", "Description": "RUB",
            "verification_source": "configured_source_binding"}


def _from_contract(writer, contract):
    """One fixed, bounded expansion; never accept an arbitrary path from chat.

    Fresh may omit a standalone currency collection. The published UNF contract
    still has a typed currency key. OData checks access to the expanded object;
    an omitted/deferred currency or denied request is not proof of its identity.
    """
    _contract_schema(writer)
    select = CONTRACT_FIELDS + ["ВалютаРасчетов/" + field for field in CURRENCY_FIELDS]
    try:
        raw, _ = writer._call("GET", CONTRACT, query={
            "$select": ",".join(select), "$expand": "ВалютаРасчетов",
            "$filter": reference_filter("Ref_Key", contract["Ref_Key"]), "$top": "2",
        })
    except TransportFailure as error:
        raise TransportFailure("Не удалось прочитать валюту договора через OData. " + str(error)) from None
    try:
        rows, more = diagnostic._payload_page(raw)
    except diagnostic.OneCDiagnosticError:
        raise TransportFailure("Не удалось прочитать валюту договора из 1С.") from None
    if more or len(rows) != 1 or not isinstance(rows[0], dict):
        raise WriteError("Не удалось однозначно проверить валюту договора в 1С.")
    row = rows[0]
    # Recheck the exact authorized contract in the same response as the currency.
    if (row.get("DeletionMark") is not False or row.get("Недействителен") is not False
            or any(field not in row or row[field] != contract[field] for field in CONTRACT_FIELDS)):
        raise WriteError("Договор изменился во время проверки. Повторно сверьте условия расчётов.")
    currency = row.get("ВалютаРасчетов")
    if (not isinstance(currency, dict) or not set(CURRENCY_FIELDS) <= currency.keys()
            or currency["DeletionMark"] is not False
            or guid(currency["Ref_Key"]) != guid(contract["ВалютаРасчетов_Key"])):
        raise WriteError("1С не вернула действующую валюту договора. Проверьте доступ OData к валютам.")
    return currency


def resolve_currency(writer, body, intent, contract):
    hint = intent.get("currency")
    key = body.get("ВалютаДокумента_Key")
    if hint and key:
        raise WriteError("Валюта указана дважды.")
    if not hint and not key:
        raise WriteError("Укажите валюту документа: currency (RUB/цифровой код ISO) либо ВалютаДокумента_Key.")
    if hint and hint.upper() == "RUB":
        hint = "643"
    if CURRENCY in writer.entities:
        where = text_filter("Code", hint) if hint else reference_filter("Ref_Key", key)
        currency = writer.active(CURRENCY, ["Code", "Description"], where)
        if not currency:
            raise WriteError("Валюта не найдена по коду ISO или ссылке в 1С.")
    else:
        if not contract:
            raise WriteError("Справочник валют не опубликован. Укажите проверенный договор либо настройте доступ OData к валютам.")
        currency = _configured_ruble(writer, contract, hint, key) or _from_contract(writer, contract)
    code = currency.get("Code")
    label = currency.get("Description")
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{3}", code.strip()) or not isinstance(label, str) or not label.strip():
        raise WriteError("1С не вернула однозначный код ISO и наименование валюты.")
    key = guid(currency["Ref_Key"])
    if (hint and hint != code.strip()) or (body.get("ВалютаДокумента_Key") and guid(body["ВалютаДокумента_Key"]) != key):
        raise WriteError("Валюта договора отличается от валюты документа. Требуется отдельная сверка условий расчётов.")
    if contract and guid(contract["ВалютаРасчетов_Key"]) != key:
        raise WriteError("Валюта договора отличается от валюты документа. Требуется отдельная сверка условий расчётов.")
    body["ВалютаДокумента_Key"] = key
    # This resolution lives only for this compilation and the current connection.
    # A configured binding must not be represented as a live currency-card read.
    writer.resolved[(CURRENCY, key)] = label
    return currency
