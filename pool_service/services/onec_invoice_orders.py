"""Bounded, scope-checked order links for purchase and sales invoice drafts."""
import json
from copy import deepcopy
from datetime import datetime
from decimal import Decimal

from pool_service import onec_diagnostic as diagnostic
from .onec_trade_items import stock_item_key
from .onec_trade_tax import number
from .onec_write_connection import WriteError, TransportFailure, compound_reference_filter, fingerprint, guid, reference_filter, text_filter

EMPTY = "00000000-0000-0000-0000-000000000000"
PROFILES = {
    "Document_ПриходнаяНакладная": ("Document_ЗаказПоставщику", "ПоложениеЗаказаПоставщику", "Catalog_СостоянияЗаказовПоставщикам"),
    "Document_РасходнаяНакладная": ("Document_ЗаказПокупателя", "ПоложениеЗаказаПокупателя", "Catalog_СостоянияЗаказовПокупателей"),
}
HEAD = ("Ref_Key", "Number", "Date", "Posted", "DeletionMark", "Организация_Key", "Контрагент_Key",
        "Договор_Key", "ВалютаДокумента_Key", "СостояниеЗаказа_Key", "Запасы")
MAX_ORDERS = 20


def _optional_key(value):
    return EMPTY if value in (None, "", EMPTY) else guid(value)


def permitted_link(owner_type, field, target):
    for invoice, (order, _position, _states) in PROFILES.items():
        if target != "StandardODATA." + order:
            continue
        if owner_type == "StandardODATA." + invoice and field in ("Заказ_Type", "ДокументОснование_Type"):
            return True
        if owner_type == "StandardODATA." + invoice + "_Запасы_RowType" and field == "Заказ_Type":
            return True
    return False


def scalar_order_link(field, target):
    return field in ("Заказ_Type", "ДокументОснование_Type") and target in {
        "StandardODATA." + profile[0] for profile in PROFILES.values()}


def automatic_order_guard(writer, entity, source):
    if entity not in PROFILES or not source or source.get("mode") != "auto" or not source.get("order_ref"):
        return None
    key = guid(source["order_ref"])
    digest = fingerprint(json.dumps([writer.config.base_url, entity, key], ensure_ascii=False))
    return "iol:" + digest[:60], key


def _page(writer, entity, fields, where, *, limit):
    writer.schema(entity, fields)
    raw, _ = writer._call("GET", entity, query={"$select": ",".join(fields), "$filter": where,
                                               "$orderby": "Date desc", "$top": str(limit + 1)})
    try:
        rows, more = diagnostic._payload_page(raw)
    except diagnostic.OneCDiagnosticError:
        raise TransportFailure("Не удалось прочитать заказы для накладной.") from None
    if more or len(rows) > limit:
        raise WriteError("Поиск заказов неполон. Укажите точный заказ в fields.Заказ и fields.Заказ_Type.")
    if any(not isinstance(row, dict) or not set(fields) <= row.keys() for row in rows):
        raise TransportFailure("Заказы возвращены без обязательных реквизитов.")
    return rows


def _signature(row):
    if row.get("ЕдиницаИзмерения_Type") != "StandardODATA.Catalog_КлассификаторЕдиницИзмерения":
        raise WriteError("В заказе или накладной не подтверждён вид единицы измерения.")
    return (stock_item_key(row), _optional_key(row.get("Характеристика_Key")), guid(row["ЕдиницаИзмерения"]))


def _mapping(source, body, *, exact):
    rows = source["Запасы"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise WriteError("В заказе недоступен полный состав из 1–100 строк.")
    lookup, positions = {}, set()
    for row in rows:
        position = number(row.get("LineNumber"), "Номер строки заказа", positive=True)
        if position != int(position) or position in positions:
            raise WriteError("Номера строк заказа повторяются или некорректны.")
        positions.add(position)
        lookup.setdefault(_signature(row), []).append(row)
    matched, used = [], {}
    for line in body["Запасы"]:
        signature = _signature(line)
        candidates = lookup.get(signature, [])
        requested = line.get("НомерСтрокиДокументаОснования")
        if requested:
            candidates = [row for row in candidates if Decimal(str(row["LineNumber"])) == Decimal(str(requested))]
        if len(candidates) != 1:
            return None
        selected = candidates[0]
        position = int(selected["LineNumber"])
        used[position] = used.get(position, Decimal(0)) + number(line["Количество"], "Количество", positive=True)
        if used[position] > number(selected["Количество"], "Количество заказа", positive=True):
            return None
        matched.append(position)
    if exact and (set(used) != {int(row["LineNumber"]) for row in rows}
                  or any(used[int(row["LineNumber"])] != number(row["Количество"], "Количество заказа", positive=True) for row in rows)):
        return None
    return matched


def _compatible(writer, source, body, closed):
    if source["DeletionMark"] is not False or type(source["Posted"]) is not bool:
        raise WriteError("Заказ удалён или его состояние недоступно.")
    if not isinstance(source["Number"], str) or not source["Number"].strip():
        raise WriteError("В заказе не подтверждён номер.")
    org = guid(source["Организация_Key"])
    if org not in {guid(key) for key in writer.config.organization_guids}:
        raise WriteError("Заказ вне области организаций подключения.")
    for field in ("Организация_Key", "Контрагент_Key", "ВалютаДокумента_Key", "Договор_Key"):
        if _optional_key(source[field]) != _optional_key(body.get(field)):
            return False
    try:
        before, after = datetime.fromisoformat(source["Date"]), datetime.fromisoformat(body["Date"])
        if before.tzinfo is not None or after.tzinfo is not None or before > after:
            return False
    except (TypeError, ValueError):
        raise WriteError("Не удалось проверить дату заказа относительно накладной.") from None
    if _optional_key(source["СостояниеЗаказа_Key"]) == closed:
        return False
    if source.get("ОтмененныеЗапасы"):
        return False
    return True


def _set(row, field, value):
    if field in row and row[field] != value:
        if field == "НомерСтрокиДокументаОснования" and Decimal(str(row[field])) == Decimal(value):
            pass
        else:
            raise WriteError("Переданная связь заказа противоречит проверенному основанию накладной.")
    row[field] = value


def complete_invoice_order(writer, entity, body, intent):
    if entity not in PROFILES:
        return
    order, position_field, states = PROFILES[entity]
    # Only an explicitly supplied header chooses a partial order. Auto-selection
    # requires a complete exact composition and refuses already invoiced orders.
    explicit = intent.get("fields", {}).get("Заказ") or intent.get("fields", {}).get("ДокументОснование")
    declared = intent.get("fields", {}).get("Заказ_Type")
    if declared and declared != "StandardODATA." + order:
        raise WriteError("Вид заказа не соответствует приобретению или реализации.")
    source_fields = list(HEAD)
    if "ОтмененныеЗапасы" in writer.schema(order, HEAD).field_types:
        source_fields.append("ОтмененныеЗапасы")
    if explicit:
        sources = [writer.active(order, source_fields, reference_filter("Ref_Key", guid(explicit)))]
        if not sources[0]:
            raise WriteError("Указанный заказ недоступен.")
    else:
        where = " and ".join([reference_filter("Организация_Key", body["Организация_Key"]),
            reference_filter("Контрагент_Key", body["Контрагент_Key"]),
            reference_filter("ВалютаДокумента_Key", body["ВалютаДокумента_Key"]),
            "Договор_Key eq guid'" + _optional_key(body.get("Договор_Key")) + "'",
            "DeletionMark eq false", "Date le datetime'" + body["Date"] + "'"])
        sources = _page(writer, order, source_fields, where, limit=MAX_ORDERS)
    selected, partial = [], False
    if sources:
        terminal = writer.active(states, ["PredefinedDataName"], text_filter("PredefinedDataName", "Завершен"))
        if not terminal:
            raise WriteError("Не удалось проверить завершённость заказа в 1С.")
        closed = guid(terminal["Ref_Key"])
        for source in sources:
            if _compatible(writer, source, body, closed):
                mapping = _mapping(source, body, exact=not explicit)
                if mapping:
                    selected.append((source, mapping))
                elif not explicit and _mapping(source, body, exact=False):
                    partial = True
                elif not explicit and {_signature(line) for line in body["Запасы"]} <= {
                        _signature(line) for line in source["Запасы"]}:
                    raise WriteError("В заказе найдены товары накладной, но количество или распределение строк "
                                     "неоднозначны. Сверьте состав и укажите заказ и номера его строк явно.")
    if len(selected) > 1:
        raise WriteError("Подходят несколько заказов. Укажите выбранный в fields.Заказ и fields.Заказ_Type.")
    if partial:
        raise WriteError("Найден заказ для частичной поставки. Сверьте состав и укажите заказ явно в fields.Заказ.")
    if not selected:
        if explicit:
            raise WriteError("Заказ не соответствует организации, контрагенту, договору, валюте, дате или строкам накладной либо завершён.")
        if any("Заказ" in line or "Заказ_Type" in line or "НомерСтрокиДокументаОснования" in line for line in body["Запасы"]):
            raise WriteError("Для связей в строках укажите единый заказ в шапке; неоднозначное распределение не поддерживается.")
        writer.invoice_order_source = {"mode": "auto", "order_ref": ""}
        return
    source, mapping = selected[0]
    key = guid(source["Ref_Key"])
    if not explicit:
        existing = _page(writer, entity, ["Ref_Key", "Date"], " and ".join([
            reference_filter("Организация_Key", body["Организация_Key"]),
            reference_filter("Контрагент_Key", body["Контрагент_Key"]),
            compound_reference_filter("Заказ", key, order), "DeletionMark eq false"]), limit=1)
        if existing:
            raise WriteError("По подходящему заказу уже есть накладная. Для частичной поставки проверьте остаток и укажите заказ явно.")
        child = entity + "_Запасы"
        writer.schema(child, ["Ref_Key", "Заказ"])
        raw, _ = writer._call("GET", child, query={"$select": "Ref_Key", "$filter": compound_reference_filter("Заказ", key, order), "$top": "1"})
        try:
            prior_rows, more = diagnostic._payload_page(raw)
        except diagnostic.OneCDiagnosticError:
            raise TransportFailure("Не удалось проверить существующие строки накладных по заказу.") from None
        if prior_rows or more:
            raise WriteError("По заказу найдены строки других накладных. Сверьте поставки и укажите заказ явно.")
    qualified = "StandardODATA." + order
    for field, value in (("Заказ", key), ("Заказ_Type", qualified), (position_field, "ВШапке"),
                         ("ДокументОснование", key), ("ДокументОснование_Type", qualified)):
        _set(body, field, value)
    for line, source_line in zip(body["Запасы"], mapping):
        for field, value in (("Заказ", key), ("Заказ_Type", qualified), ("НомерСтрокиДокументаОснования", source_line)):
            _set(line, field, value)
    writer.invoice_order_source = {"mode": "explicit" if explicit else "auto", "order_ref": key,
        "order_number": source["Number"], "source_lines": mapping,
        "digest": fingerprint(json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":")))}
    writer.resolved[(order, key)] = source["Number"]


def verify_invoice_order(writer, entity, body, intent, approved):
    if entity not in PROFILES:
        return
    if approved is None:
        raise WriteError("Старый план накладной не проверен по заказам. Подготовьте новый запрос; запись не выполнялась.")
    checked = deepcopy(body)
    # The source line numbers are derived, not a way to resolve an ambiguity
    # introduced into a source after its initial automatic selection.
    if not (intent.get("fields", {}).get("Заказ") or intent.get("fields", {}).get("ДокументОснование")):
        for row in checked["Запасы"]:
            row.pop("НомерСтрокиДокументаОснования", None)
    complete_invoice_order(writer, entity, checked, intent)
    if writer.invoice_order_source != approved or checked != body:
        raise WriteError("Заказ или состав основания изменился после подготовки. Накладная не записана.")
