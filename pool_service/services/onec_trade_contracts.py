"""Select a unique active contract without guessing its owner or organization."""
import json
from copy import deepcopy
from datetime import date, datetime

from .onec_write_connection import WriteError, compound_reference_filter, fingerprint, guid, reference_filter, text_filter

PARTIES = "Catalog_Контрагенты"
CONTRACTS = "Catalog_ДоговорыКонтрагентов"
FIELDS = ("Owner", "Owner_Type", "Организация_Key", "ВалютаРасчетов_Key", "Недействителен")
AUTO_FIELDS = ("ВидДоговора", "ДатаДоговора", "СрокДействия")
KINDS = {
    "Document_ЗаказПокупателя": "СПокупателем", "Document_РасходнаяНакладная": "СПокупателем",
    "Document_ЗаказПоставщику": "СПоставщиком", "Document_ПриходнаяНакладная": "СПоставщиком",
    "Document_ДополнительныеРасходы": "СПоставщиком",
}


def _local_day(value):
    try:
        value = datetime.fromisoformat(value)
        if value.tzinfo is not None:
            raise ValueError
    except (ValueError, TypeError):
        raise WriteError("Не удалось проверить даты автоматически выбранного договора.") from None
    return value.date()


def _check_auto_contract(contract, entity, body):
    if contract["ВидДоговора"] != KINDS[entity]:
        raise WriteError("Вид автоматически выбранного договора не подходит для документа.")
    day, start, end = [_local_day(value) for value in
                      (body["Date"], contract["ДатаДоговора"], contract["СрокДействия"])]
    # 1C's empty date is unbounded; the final calendar day remains valid.
    if (start != date.min and day < start) or (end != date.min and day > end):
        raise WriteError("Дата документа вне срока автоматически выбранного договора. Уточните договор.")


def resolve_contract(writer, entity, body):
    writer.trade_contract_source = None
    org, party = guid(body["Организация_Key"]), guid(body["Контрагент_Key"])
    if org not in {guid(key) for key in writer.config.organization_guids}:
        raise WriteError("Организация договора вне области подключения.")
    owner = writer.active(PARTIES, ["ВестиРасчетыПоДоговорам"], reference_filter("Ref_Key", party))
    if not owner or type(owner["ВестиРасчетыПоДоговорам"]) is not bool:
        raise WriteError("Не удалось проверить расчёты по договорам контрагента.")
    automatic = owner["ВестиРасчетыПоДоговорам"] and not body.get("Договор_Key")
    if not automatic and not body.get("Договор_Key"):
        return None
    fields = (*FIELDS, *(AUTO_FIELDS if automatic else ()))
    schema = writer.schema(CONTRACTS, ["Description", *fields])
    folder = False if "IsFolder" in schema.field_types else None
    if automatic:
        if entity not in KINDS:
            raise WriteError("Для этого вида документа автоматический выбор договора не поддерживается.")
        day = _local_day(body["Date"]).isoformat()
        # 1C's documented composite-reference comparison requires cast(guid,...).
        # A plain Owner eq 'uuid' can return no rows for an existing contract.
        where = " and ".join((compound_reference_filter("Owner", party, PARTIES),
            reference_filter("Организация_Key", org), text_filter("ВидДоговора", KINDS[entity]),
            "DeletionMark eq false", "Недействителен eq false",
            "ДатаДоговора le datetime'" + day + "T23:59:59'",
            "(СрокДействия eq datetime'0001-01-01T00:00:00' or СрокДействия ge datetime'" + day + "T00:00:00')"))
        if folder is False:
            where += " and IsFolder eq false"
    else:
        where = reference_filter("Ref_Key", body["Договор_Key"])
    # active() reads at most two rows and rejects ambiguity/incomplete pages.
    contract = writer.active(CONTRACTS, ["Description", *fields], where, folder=folder)
    if not contract:
        raise WriteError("Действующий договор контрагента не найден. Укажите проверенный fields.Договор_Key.")
    if (contract["Недействителен"] is not False or contract["Owner_Type"] != "StandardODATA." + PARTIES
            or guid(contract["Owner"]) != party or guid(contract["Организация_Key"]) != org):
        raise WriteError("Договор не относится к выбранной организации и контрагенту либо недействителен.")
    guid(contract["ВалютаРасчетов_Key"])
    key = guid(contract["Ref_Key"])
    if automatic:
        _check_auto_contract(contract, entity, body)
        source = {field: contract[field] for field in ("Ref_Key", "DeletionMark", *fields)}
        writer.trade_contract_source = {"mode": "unique", "ref_key": key,
            "digest": fingerprint(json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":")))}
        body["Договор_Key"] = key
    writer.resolved[(CONTRACTS, key)] = contract["Description"]
    return contract


def verify_auto_contract(writer, entity, body, approved):
    checked = deepcopy(body)
    checked.pop("Договор_Key", None)
    resolve_contract(writer, entity, checked)
    if writer.trade_contract_source != approved or checked.get("Договор_Key") != body.get("Договор_Key"):
        raise WriteError("Автоматически выбранный договор изменился после подготовки. Документ не записан.")
