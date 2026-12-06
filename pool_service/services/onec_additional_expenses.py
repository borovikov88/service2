"""UNF acquisition-linked expenses; source goods are read, never supplied by chat."""
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

from .onec_write_connection import ITEMS, UNITS, WriteError, guid, reference_filter
from .onec_trade_tax import CENT, EXTRA_EXPENSES, money, number

RECEIPT = "Document_ПриходнаяНакладная"
EMPTY = "00000000-0000-0000-0000-000000000000"
HEADER = {
    "Date", "Организация_Key", "Контрагент_Key", "ВалютаДокумента_Key", "Договор_Key",
    "НомерВходящегоДокумента", "ДатаВходящегоДокумента", "Комментарий", "Курс", "Кратность",
    "НДСВключатьВСтоимость", "СуммаВключаетНДС", "НалогообложениеНДС", "СуммаДокумента", "Расходы",
}
ALLOCATION = {"Коэффициент", "СуммаРасходов", "СуммаРасходовБезНДС"}


def _source_stock(writer, body, refs):
    rows, cards = [], {}
    for key in refs:
        source = writer.active(RECEIPT,
            ["Number", "Posted", "Организация_Key", "ВалютаДокумента_Key", "СуммаВключаетНДС", "СтруктурнаяЕдиница_Key", "Запасы"],
            reference_filter("Ref_Key", key))
        if not source or guid(source["Ref_Key"]) != guid(key) or source["Posted"] is not True:
            raise WriteError("Выберите существующее проведённое приобретение без пометки удаления.")
        if guid(source["Организация_Key"]) != guid(body["Организация_Key"]):
            raise WriteError("Приобретение относится к другой организации.")
        if guid(source["ВалютаДокумента_Key"]) != guid(body["ВалютаДокумента_Key"]):
            raise WriteError("Валюта приобретения отличается от валюты дополнительных расходов. Пересчёт валют не поддерживается.")
        entries = source["Запасы"]
        if type(source["СуммаВключаетНДС"]) is not bool or not isinstance(entries, list) or not 1 <= len(entries) <= 100:
            raise WriteError("Приобретение должно содержать от 1 до 100 полностью доступных строк.")
        positions = [number(row.get("LineNumber"), "Номер строки", positive=True) for row in entries if isinstance(row, dict)]
        if len(positions) != len(entries) or len(set(positions)) != len(positions) or any(p != int(p) for p in positions):
            raise WriteError("Строки приобретения неполны или повторяются.")
        added = 0
        for entry in sorted(entries, key=lambda row: number(row["LineNumber"], "Номер строки")):
            item = guid(entry.get("Номенклатура_Key"))
            if item not in cards:
                cards[item] = writer.active(ITEMS, ["ТипНоменклатуры", "ЕдиницаИзмерения_Key"], reference_filter("Ref_Key", item), folder=False)
            card = cards[item]
            if not card or card["ТипНоменклатуры"] not in {"Запас", "Услуга", "Работа"}:
                raise WriteError("Не удалось проверить товар приобретения.")
            if card["ТипНоменклатуры"] != "Запас":
                continue
            unit = guid(entry.get("ЕдиницаИзмерения"))
            if entry.get("ЕдиницаИзмерения_Type") != "StandardODATA." + UNITS or unit != guid(card["ЕдиницаИзмерения_Key"]):
                raise WriteError("Единица товара приобретения требует пересчёта упаковки. Автоматическое распределение остановлено.")
            quantity = number(entry.get("Количество"), "Количество приобретения", positive=True)
            gross, vat = (number(entry.get(name), name) for name in ("Всего", "СуммаНДС"))
            if gross != money(gross) or vat != money(vat) or vat > gross:
                raise WriteError("Суммы товара приобретения требуют сверки.")
            original_amount = gross if source["СуммаВключаетНДС"] else gross - vat
            if number(entry.get("Сумма"), "Сумма приобретения") != original_amount:
                raise WriteError("Итог строки приобретения не соответствует её НДС.")
            amount = gross if body["СуммаВключаетНДС"] else gross - vat
            price = number(entry.get("Цена"), "Цена приобретения")
            if source["СуммаВключаетНДС"] != body["СуммаВключаетНДС"]:
                price = (amount / quantity).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
            location = entry.get("СтруктурнаяЕдиница_Key")
            if not location or location == EMPTY:
                location = source["СтруктурнаяЕдиница_Key"]
            if not location or location == EMPTY:
                raise WriteError("В приобретении не указан склад товара.")
            out = {"LineNumber": len(rows) + 1, "Номенклатура_Key": item,
                   "ДокументПоступления": guid(key), "ДокументПоступления_Type": "StandardODATA." + RECEIPT,
                   "Количество": str(quantity), "ЕдиницаИзмерения": unit, "ЕдиницаИзмерения_Type": "StandardODATA." + UNITS,
                   "Цена": str(price), "Сумма": str(amount), "Всего": str(gross), "СуммаНДС": str(vat),
                   "СтавкаНДС_Key": guid(entry.get("СтавкаНДС_Key")), "СтруктурнаяЕдиница_Key": guid(location)}
            for name in ("Характеристика_Key", "Партия_Key", "ЗаказПокупателя_Key"):
                if entry.get(name) and entry[name] != EMPTY:
                    out[name] = guid(entry[name])
            rows.append(out)
            added += 1
        if not added:
            raise WriteError("В выбранном приобретении нет товаров для распределения расходов.")
    if len(rows) + len(body.get("Расходы", [])) > 100:
        raise WriteError("Товары приобретений и расходы вместе должны содержать не более 100 строк.")
    return rows


def _distribute(total, weights, capacities=None):
    """Largest remainder in kopecks, with VAT bounded by each gross allocation."""
    denominator = sum(weights)
    if denominator <= 0:
        raise WriteError("База распределения равна нулю. Выберите распределение по количеству.")
    ideal = [total * weight / denominator for weight in weights]
    parts = [value.quantize(CENT, rounding=ROUND_DOWN) for value in ideal]
    if capacities is not None:
        parts = [min(value, capacity) for value, capacity in zip(parts, capacities)]
    remaining = int((total - sum(parts)) / CENT)
    order = sorted(range(len(parts)), key=lambda index: (-(ideal[index] - parts[index]), index))
    while remaining:
        changed = False
        for index in order:
            if remaining and weights[index] and (capacities is None or parts[index] + CENT <= capacities[index]):
                parts[index] += CENT
                remaining -= 1
                changed = True
        if not changed:
            raise WriteError("Не удалось распределить расходы без потери копеек.")
    return parts


def complete_expenses(writer, body, intent):
    if set(body) - HEADER:
        raise WriteError("В дополнительных расходах товары и склады заполняются из приобретений. Передайте только расходы и purchase_receipts.")
    refs = intent.get("purchase_receipts")
    if not refs:
        raise WriteError("Для дополнительных расходов укажите purchase_receipts — ссылки на приобретения.")
    rows = _source_stock(writer, body, refs)
    method = intent.get("allocation_method", "amount")
    weights = [number(row["Всего" if method == "amount" else "Количество"], "База распределения") for row in rows]
    gross = number(body["СуммаДокумента"], "Сумма расходов", positive=True)
    vat = sum(number(row["СуммаНДС"], "НДС расходов") for row in body["Расходы"])
    allocated = _distribute(gross, weights)
    taxes = _distribute(vat, weights, allocated)
    for row, weight, amount, tax in zip(rows, weights, allocated, taxes):
        row.update(Коэффициент=str(weight), СуммаРасходов=str(amount), СуммаРасходовБезНДС=str(amount - tax))
    body["Запасы"] = rows
    body["ПоложениеСклада"] = "ВТабличнойЧасти"
    require_expense_snapshot(body)


def require_expense_snapshot(body):
    required = {"Организация_Key", "Контрагент_Key", "ВалютаДокумента_Key", "НалогообложениеНДС",
                "СуммаВключаетНДС", "НДСВключатьВСтоимость", "СуммаДокумента", "Курс", "Кратность"}
    cost_columns = {"Номенклатура_Key", "Количество", "Цена", "ЕдиницаИзмерения", "СтавкаНДС_Key", "Сумма", "СуммаНДС", "Всего"}
    stock_columns = cost_columns | ALLOCATION | {"ДокументПоступления", "ДокументПоступления_Type", "СтруктурнаяЕдиница_Key"}
    costs, stock = body.get("Расходы"), body.get("Запасы")
    if (not required <= body.keys() or not costs or not stock
            or any(not cost_columns <= row.keys() for row in costs)
            or any(not stock_columns <= row.keys() for row in stock)):
        raise WriteError("Сохранённый план дополнительных расходов не содержит проверенного распределения. Подготовьте новый запрос.")
    total = number(body["СуммаДокумента"], "Сумма расходов", positive=True)
    vat = sum(number(row["СуммаНДС"], "НДС расходов") for row in costs)
    if (sum(number(row["Всего"], "Расходы") for row in costs) != total
            or sum(number(row["СуммаРасходов"], "Распределение") for row in stock) != total
            or sum(number(row["СуммаРасходовБезНДС"], "Распределение без НДС") for row in stock) != total - vat
            or any(number(row["СуммаРасходовБезНДС"], "Расходы без НДС") > number(row["СуммаРасходов"], "Расходы") for row in stock)
            or any(row["ДокументПоступления_Type"] != "StandardODATA." + RECEIPT for row in stock)):
        raise WriteError("Распределение дополнительных расходов или НДС не совпадает с итогом документа.")


def verify_expense_sources(writer, body):
    """Recheck a frozen, never-attempted plan before claiming its first write."""
    refs = list(dict.fromkeys(row["ДокументПоступления"] for row in body["Запасы"]))
    current = _source_stock(writer, body, refs)
    planned = [{key: value for key, value in row.items() if key not in ALLOCATION} for row in body["Запасы"]]
    if current != planned:
        raise WriteError("Приобретение изменилось после подготовки расходов. Сверьте исходный документ; запись не выполнялась.")
