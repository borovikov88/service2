"""Receipt-based UNF price drafts; never post or update the price register."""
import json
from datetime import datetime
from decimal import Decimal

from .onec_write_connection import ITEMS, UNITS, WriteError, fingerprint, guid, reference_filter, text_filter
from .onec_trade_tax import money, number
from pool_service.finance_imports.odata_crm_orders import _currency_codes

PRICE_SETTING = "Document_УстановкаЦенНоменклатуры"
PRICE_TYPES = "Catalog_ВидыЦен"
RECEIPT = "Document_ПриходнаяНакладная"
EMPTY = "00000000-0000-0000-0000-000000000000"
PRICE_OPTIONS = ("Description", "ТипВидаЦен", "ВалютаЦены_Key", "ЦенаВключаетНДС",
                 "Недействителен", "РассчитыватьАвтоматически", "НесколькоВалютДляЦен")


def check_price_source_scope(writer, key):
    source = writer.active(RECEIPT, ["Организация_Key"], reference_filter("Ref_Key", key))
    if not source or guid(source["Ref_Key"]) != guid(key):
        raise WriteError("Поступление-основание отсутствует или недоступно.")
    org = guid(source["Организация_Key"])
    if org not in {guid(value) for value in writer.config.organization_guids}:
        raise WriteError("Поступление-основание вне области организаций подключения 1С.")
    return org


def _price_type(writer, hint, currency):
    if writer.schema(PRICE_TYPES, PRICE_OPTIONS).field_types["ВалютаЦены_Key"] != "Edm.Guid":
        raise WriteError("Вид цены не содержит ожидаемую ссылку валюты.")
    try:
        key = guid(hint)
    except WriteError:
        where = text_filter("Description", hint)
    else:
        where = reference_filter("Ref_Key", key)
    row = writer.active(PRICE_TYPES, PRICE_OPTIONS, where)
    if (not row or row["Недействителен"] is not False or row["ТипВидаЦен"] != "Статический"
            or row["РассчитыватьАвтоматически"] is not False):
        raise WriteError("Выберите действующий статический вид цены без автоматического расчёта. Формульные цены не устанавливаются вручную.")
    if row["НесколькоВалютДляЦен"] is not False or guid(row["ВалютаЦены_Key"]) != currency:
        raise WriteError("Валюта вида цены должна совпадать с валютой поступления. Пересчёт валют и многовалютные виды цен не поддерживаются.")
    if type(row["ЦенаВключаетНДС"]) is not bool:
        raise WriteError("В виде цены не определено включение НДС.")
    return row


def _currency(writer, key):
    entity = "Catalog_Валюты"
    if entity in writer.entities:
        # A published-but-denied/deleted currency never falls back to configuration.
        currency = writer.active(entity, ["Description"], reference_filter("Ref_Key", key))
        if not currency or guid(currency["Ref_Key"]) != key:
            raise WriteError("Валюта поступления отсутствует или недоступна.")
        writer.resolved[(entity, key)] = currency["Description"]
        return "live_currency_card"
    if _currency_codes(writer.config).get(key) != "RUB":
        raise WriteError("Валюта поступления не подтверждена: справочник валют не опубликован и нет действующей рублёвой привязки этого источника.")
    writer.resolved[(entity, key)] = "RUB"
    return "configured_source_binding"


def _source(writer, key, date):
    fields = ["Number", "Date", "Posted", "Организация_Key", "ВалютаДокумента_Key", "СуммаВключаетНДС", "Запасы"]
    if writer.schema(RECEIPT, fields).field_types["ВалютаДокумента_Key"] != "Edm.Guid":
        raise WriteError("Поступление не содержит ожидаемую ссылку валюты.")
    source = writer.active(RECEIPT, fields, reference_filter("Ref_Key", key))
    if not source or guid(source["Ref_Key"]) != key or source["Posted"] is not True:
        raise WriteError("Для установки цен выберите проведённое поступление без пометки удаления.")
    org = guid(source["Организация_Key"])
    if org not in {guid(value) for value in writer.config.organization_guids}:
        raise WriteError("Поступление-основание вне области организаций подключения 1С.")
    try:
        source_date, target_date = datetime.fromisoformat(source["Date"]), datetime.fromisoformat(date)
        if source_date.tzinfo is not None or target_date.tzinfo is not None or target_date < source_date:
            raise ValueError
    except (ValueError, TypeError):
        raise WriteError("Дата установки цен должна быть не раньше поступления, в локальном времени учёта 1С.") from None
    entries = source["Запасы"]
    if type(source["СуммаВключаетНДС"]) is not bool or not isinstance(entries, list) or not 1 <= len(entries) <= 100:
        raise WriteError("В поступлении должны быть доступны от 1 до 100 строк и признак НДС.")
    positions = [number(row.get("LineNumber"), "Номер строки", positive=True) for row in entries if isinstance(row, dict)]
    if len(positions) != len(entries) or len(set(positions)) != len(positions) or any(p != int(p) for p in positions):
        raise WriteError("Номера строк поступления неполны или повторяются.")
    return source


def complete_prices(writer, body, intent):
    """Compile only source-backed goods and explicitly selected price rules."""
    from .onec_write_documents import find_party
    from .onec_write_validation import checked_ref

    spec = intent.get("price_setting")
    if not spec:
        raise WriteError("Для установки цен укажите price_setting: поступление, вид цены и способ заполнения.")
    if (set(body) - {"Date", "Комментарий"} or intent.get("lines") or intent.get("tables")
            or any(name in intent for name in ("counterparty", "source_number", "source_date", "currency", "tax"))):
        raise WriteError("Установка цен заполняется из поступления через price_setting; ручные строки, валюта и налоговые реквизиты здесь не применяются.")
    source = _source(writer, spec["purchase_receipt"], body["Date"])
    org = guid(source["Организация_Key"])
    if intent.get("organization") and find_party(writer, "Catalog_Организации", intent["organization"]) != org:
        raise WriteError("Выбранная организация не совпадает с организацией поступления.")
    checked_ref(writer, "Catalog_Организации", org)
    currency = guid(source["ВалютаДокумента_Key"])
    currency_proof = _currency(writer, currency)
    kind = _price_type(writer, spec["price_type"], currency)
    type_key = guid(kind["Ref_Key"])
    writer.resolved[(PRICE_TYPES, type_key)] = kind["Description"]
    explicit = {row["source_line"]: row["price"] for row in spec.get("prices", [])}
    rows, identities, positions, evidence, cards = [], {}, set(), [], {}
    for entry in sorted(source["Запасы"], key=lambda row: number(row["LineNumber"], "Номер строки")):
        position = int(number(entry["LineNumber"], "Номер строки", positive=True))
        item = guid(entry.get("Номенклатура_Key"))
        if item not in cards:
            cards[item] = writer.active(ITEMS, ["Description", "ТипНоменклатуры", "ЕдиницаИзмерения_Key"],
                                       reference_filter("Ref_Key", item), folder=False)
        card = cards[item]
        if not card or card["ТипНоменклатуры"] not in {"Запас", "Услуга", "Работа"}:
            raise WriteError("Не удалось проверить номенклатуру поступления.")
        if card["ТипНоменклатуры"] != "Запас":
            evidence.append({"position": position, "item": item, "type": card["ТипНоменклатуры"]})
            continue
        positions.add(position)
        unit = guid(entry.get("ЕдиницаИзмерения"))
        if entry.get("ЕдиницаИзмерения_Type") != "StandardODATA." + UNITS or unit != guid(card["ЕдиницаИзмерения_Key"]):
            raise WriteError("Единица поступления требует пересчёта упаковки. Установка цен остановлена.")
        qty = number(entry.get("Количество"), "Количество поступления", positive=True)
        gross, vat, amount = (number(entry.get(name), name) for name in ("Всего", "СуммаНДС", "Сумма"))
        if (gross != money(gross) or vat != money(vat) or vat > gross
                or amount != (gross if source["СуммаВключаетНДС"] else gross - vat)):
            raise WriteError("Стоимость или НДС строки поступления требуют сверки.")
        characteristic = entry.get("Характеристика_Key")
        characteristic = guid(characteristic) if characteristic and characteristic != EMPTY else None
        base = (gross if kind["ЦенаВключаетНДС"] else gross - vat) / qty
        if spec["method"] == "explicit":
            if position not in explicit:
                raise WriteError("Укажите новую цену для каждой товарной строки поступления по source_line.")
            price = number(explicit[position], "Новая цена")
        else:
            multiplier = 1 + number(spec.get("markup_percent", "0"), "Наценка") / Decimal(100)
            price = money(base * multiplier)
        row = {"Номенклатура_Key": item, "ВидЦены_Key": type_key, "Валюта_Key": currency, "Цена": str(price),
               "ЕдиницаИзмерения": unit, "ЕдиницаИзмерения_Type": "StandardODATA." + UNITS,
               "ЕдиницаИзмеренияЦены": unit, "ЕдиницаИзмеренияЦены_Type": "StandardODATA." + UNITS}
        if characteristic:
            row["Характеристика_Key"] = characteristic
        identity = (item, characteristic, unit)
        if identity in identities and rows[identities[identity]]["Цена"] != row["Цена"]:
            raise WriteError("Один товар с одинаковой характеристикой и единицей имеет разные новые цены. Задайте одинаковую явную цену для повторяющихся строк.")
        if identity not in identities:
            identities[identity] = len(rows)
            rows.append({"LineNumber": len(rows) + 1, **row})
        evidence.append({"position": position, "item": item, "characteristic": characteristic, "unit": unit,
                         "quantity": str(qty), "total": str(gross), "vat": str(vat), "amount": str(amount)})
        writer.reviewed_lines.append({"position": position, "name": card["Description"],
                                      "price_type": kind["Description"], "price": str(price)})
    if not rows or (spec["method"] == "explicit" and set(explicit) != positions):
        raise WriteError("Для установки цен нужны товары поступления; явные цены должны соответствовать только его товарным строкам.")
    body.update(ДокументОснование=spec["purchase_receipt"], ДокументОснование_Type="StandardODATA." + RECEIPT, Запасы=rows)
    writer.price_source_digest = fingerprint(json.dumps({
        "receipt": spec["purchase_receipt"], "organization": org, "date": source["Date"],
        "price_includes_vat": source["СуммаВключаетНДС"], "currency_proof": currency_proof, "kind": kind, "rows": evidence,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def verify_price_source(writer, body, intent, digest=None):
    """Only before first POST: recompile and compare a frozen plan and its sources."""
    expected = {key: value for key, value in body.items() if key not in {"Ref_Key", "Posted", "Автор_Key"}}
    current = {key: value for key, value in expected.items() if key in {"Date", "Комментарий"}}
    complete_prices(writer, current, intent)
    if current != expected or (digest is not None and writer.price_source_digest != digest):
        raise WriteError("Поступление или вид цены изменились после подготовки. Сверьте основание; запись не выполнялась.")
