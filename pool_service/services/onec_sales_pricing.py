"""Current retail prices and explicit manual line discounts for sales drafts."""
import json
from copy import deepcopy
from datetime import datetime

from pool_service import onec_diagnostic as diagnostic
from .onec_trade_items import stock_item_key
from .onec_trade_tax import SALES, money, number, _put_amount
from .onec_write_connection import (
    ITEMS, UNITS, WriteError, TransportFailure, compound_reference_filter,
    fingerprint, guid, reference_filter,
)
from .onec_price_setting import PRICE_TYPES, _price_type

PRICES = "InformationRegister_ЦеныНоменклатуры"
RETAIL = "Розничная цена"
EMPTY = "00000000-0000-0000-0000-000000000000"
PERCENT = "ПроцентСкидкиНаценки"
DISCOUNT = "СуммаСкидкиНаценки"
PRICE_FIELDS = ("Period", "Номенклатура_Key", "ВидЦен_Key", "Характеристика_Key",
                "ЕдиницаИзмерения", "ЕдиницаИзмерения_Type", "ВалютаЦены_Key", "Цена", "Актуальность")


def _characteristic(value):
    return EMPTY if value in (None, "", EMPTY) else guid(value)


def _latest_price(writer, item, kind, characteristic, unit, before):
    writer.schema(PRICES, PRICE_FIELDS)
    try:
        cutoff = datetime.fromisoformat(before)
        if cutoff.tzinfo is not None:
            raise ValueError
    except (ValueError, TypeError):
        raise WriteError("Для розничной цены нужна локальная дата документа 1С.") from None
    where = " and ".join((reference_filter("Номенклатура_Key", item), reference_filter("ВидЦен_Key", kind),
        "Характеристика_Key eq guid'" + characteristic + "'",
        compound_reference_filter("ЕдиницаИзмерения", unit, UNITS),
        "Period le datetime'" + cutoff.isoformat() + "'"))
    raw, _ = writer._call("GET", PRICES, query={"$select": ",".join(PRICE_FIELDS), "$filter": where,
                                              "$orderby": "Period desc", "$top": "2"})
    try:
        rows, more = diagnostic._payload_page(raw)
        if len(rows) > 2 or (more and len(rows) < 2):
            raise ValueError
        dates = []
        for row in rows:
            if not isinstance(row, dict) or not set(PRICE_FIELDS) <= row.keys():
                raise ValueError
            stamp = datetime.fromisoformat(row["Period"])
            if stamp.tzinfo is not None or stamp > cutoff:
                raise ValueError
            if (guid(row["Номенклатура_Key"]) != item or guid(row["ВидЦен_Key"]) != kind
                    or (row["Характеристика_Key"] if row["Характеристика_Key"] == EMPTY else guid(row["Характеристика_Key"])) != characteristic
                    or guid(row["ЕдиницаИзмерения"]) != unit
                    or row["ЕдиницаИзмерения_Type"] != "StandardODATA." + UNITS):
                raise ValueError
            dates.append(stamp)
        if len(dates) == 2 and dates[0] <= dates[1]:
            raise ValueError
    except (diagnostic.OneCDiagnosticError, ValueError, TypeError, KeyError):
        raise TransportFailure("История розничной цены неоднозначна или неполна. Запись остановлена.") from None
    if not rows or rows[0]["Актуальность"] is not True:
        raise WriteError("На дату документа нет действующей розничной цены для товара, характеристики и единицы. Заполните её в 1С; прежняя продажа не заменяет прайс.")
    return {name: rows[0][name] for name in PRICE_FIELDS}


def complete_sales_prices(writer, entity, body):
    if entity not in SALES:
        return
    # This business lookup runs only inside the same authorized, scoped document compiler.
    if guid(body["Организация_Key"]) not in {guid(key) for key in writer.config.organization_guids}:
        raise WriteError("Организация вне области подключения 1С.")
    writer.schema(entity, ("ВидЦен_Key",))
    kind = _price_type(writer, body.get("ВидЦен_Key") or RETAIL, guid(body["ВалютаДокумента_Key"]))
    if kind["Description"].strip().casefold() != RETAIL.casefold():
        raise WriteError("Для продажи используйте вид «Розничная цена»; скидку задайте отдельно в строках.")
    if kind["ЦенаВключаетНДС"] is not body["СуммаВключаетНДС"]:
        raise WriteError("Признак НДС документа должен совпадать с розничным видом цены.")
    body["ВидЦен_Key"] = guid(kind["Ref_Key"])
    writer.resolved[(PRICE_TYPES, body["ВидЦен_Key"])] = kind["Description"]
    cache, proof = {}, []
    for index, row in enumerate(body["Запасы"], 1):
        item = stock_item_key(row)
        card = writer.active(ITEMS, ["ЕдиницаИзмерения_Key"], reference_filter("Ref_Key", item), folder=False)
        if not card or guid(card["Ref_Key"]) != item:
            raise WriteError("Товар розничной строки недоступен.")
        unit = guid(card["ЕдиницаИзмерения_Key"])
        characteristic = _characteristic(row.get("Характеристика_Key"))
        key = (item, characteristic, unit)
        if key not in cache:
            cache[key] = _latest_price(writer, item, body["ВидЦен_Key"], characteristic, unit, body["Date"])
        price_row = cache[key]
        if guid(price_row["ВалютаЦены_Key"]) != guid(body["ВалютаДокумента_Key"]):
            raise WriteError("Валюта розничной цены не совпадает с документом.")
        retail = number(price_row["Цена"], "Розничная цена", positive=True)
        if "Цена" in row and number(row["Цена"], "Цена") != retail:
            raise WriteError(f"Строка {index}: розничная цена в 1С — {retail}. Переданная цена отличается; не уменьшайте её на скидку и не берите из прежней продажи.")
        row["Цена"] = str(retail)
        proof.append(price_row)
    writer.sales_price_source_digest = fingerprint(json.dumps(
        {"date": body["Date"], "kind": kind, "prices": proof}, sort_keys=True, ensure_ascii=False, default=str))


def manual_discount(row, quantity, price):
    percent = number(row.get(PERCENT, 0), "Ручная скидка, %")
    if percent > 100:
        raise WriteError("Ручная скидка должна быть от 0 до 100 процентов.")
    base = money(price * quantity)
    discount = money(base * percent / 100)
    row[PERCENT] = str(percent)
    _put_amount(row, DISCOUNT, discount)
    return base - discount


def verify_sales_prices(writer, entity, body, expected_digest):
    if entity not in SALES:
        return
    if not expected_digest or "ВидЦен_Key" not in body or any(
            not {PERCENT, DISCOUNT} <= row.keys() for row in body.get("Запасы", [])):
        raise WriteError("Старый план продажи не содержит розничных цен и ручных скидок. Подготовьте новый запрос; запись не выполнялась.")
    checked = deepcopy(body)
    complete_sales_prices(writer, entity, checked)
    if writer.sales_price_source_digest != expected_digest:
        raise WriteError("Розничные цены изменились после подготовки. Сверьте новый расчёт; запись не выполнялась.")
