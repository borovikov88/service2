"""Explicit, checked UNF trade amounts. Never derive tax facts from free text."""
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .onec_write_connection import ITEMS, UNITS, WriteError, guid, reference_filter
from .onec_trade_currency import resolve_currency
from .onec_trade_items import stock_item_key
from .onec_trade_contracts import resolve_contract

PURCHASES = {"Document_ЗаказПоставщику", "Document_ПриходнаяНакладная"}
SALES = {"Document_ЗаказПокупателя", "Document_РасходнаяНакладная"}
TRADE = PURCHASES | SALES
EXTRA_EXPENSES = "Document_ДополнительныеРасходы"
FINANCIAL_DOCUMENTS = TRADE | {EXTRA_EXPENSES}
RATES = "Catalog_СтавкиНДС"
POLICY = "InformationRegister_НастройкиУчетаНДС"
ORG = "Catalog_Организации"
CENT = Decimal("0.01")
CATEGORIES = {"Общая", "Пониженная", "Нулевая", "БезНДС"}
OPERATIONS = {
    "Document_ЗаказПоставщику": "ЗаказНаЗакупку",
    "Document_ЗаказПокупателя": "ЗаказНаПродажу",
    "Document_ПриходнаяНакладная": "ПоступлениеОтПоставщика",
    "Document_РасходнаяНакладная": "ПродажаПокупателю",
}


def number(value, name, *, positive=False):
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError
        out = Decimal(str(value).replace(",", "."))
        if not out.is_finite() or out < 0 or out >= Decimal("1e16") or (positive and not out):
            raise ValueError
        return out
    except (ValueError, InvalidOperation):
        raise WriteError(f"Укажите корректное значение «{name}».") from None


def money(value):
    try:
        if abs(value) >= Decimal("1e16"):
            raise InvalidOperation
        return value.quantize(CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise WriteError("Сумма превышает допустимую точность документа.") from None


def _put_amount(row, field, value, *, tolerance=Decimal(0)):
    if field in row and abs(number(row[field], field) - value) > tolerance:
        raise WriteError(f"«{field}» не совпадает с расчётом. Сверьте цену, количество, скидку и НДС исходного документа.")
    if field in row and number(row[field], field) != money(number(row[field], field)):
        raise WriteError(f"«{field}» должна быть указана с точностью до копейки.")
    row[field] = str(number(row[field], field) if field in row else value)
    return Decimal(row[field])


def _rate(writer, *, key=None, hint=None):
    fields = ["Description", "Ставка", "НеОблагается", "Расчетная", "ВидСтавкиНДС"]
    if key:
        where = reference_filter("Ref_Key", key)
    elif hint is not None:
        label = str(hint).strip().replace("%", "").strip()
        if label.casefold().replace(" ", "") in {"безндс", "none"}:
            where = "НеОблагается eq true and Расчетная eq false"
        else:
            percent = number(label, "ставка НДС")
            if percent > 100:
                raise WriteError("Ставка НДС превышает 100%.")
            where = f"Ставка eq {percent} and НеОблагается eq false and Расчетная eq false"
    else:
        raise WriteError("Укажите ставку НДС каждой закупочной строки из исходного документа, в том числе «Без НДС» явно.")
    row = writer.active(RATES, fields, where)
    if not row:
        raise WriteError("Ставка НДС не найдена в действующем справочнике 1С.")
    percent = number(row["Ставка"], "ставка НДС")
    if row["Расчетная"] is not False or type(row["НеОблагается"]) is not bool or percent > 100:
        raise WriteError("Для обычного торгового документа нужна прямая ставка НДС, не расчётная ставка аванса.")
    if row["НеОблагается"] and percent:
        raise WriteError("Некорректная ставка «Без НДС» в справочнике.")
    writer.resolved[(RATES, guid(row["Ref_Key"]))] = row["Description"]
    return row


def _general_rate(document_date):
    day = date.fromisoformat(document_date[:10])
    if day < date(2019, 1, 1):
        raise WriteError("Для продажи до 2019 года требуется отдельный профиль налогового расчёта.")
    return "22" if day >= date(2026, 1, 1) else "20"


def seller_policy(writer, org, document_date, *, confirmed_general_rate=None):
    """Prefer effective 1C policy; explicit sales terms can fill an empty history."""
    writer.sales_vat_source = None
    fields = ["Period", "Организация_Key", "ПрименяетсяОсвобождениеОтУплатыНДС", "СтавкаНалогообложенияПриУСН"]
    record = writer.latest(POLICY, fields, reference_filter("Организация_Key", org), document_date)
    if record is None:
        # Only an actual empty, successfully read history permits this path.
        # Access/transport/schema errors and ambiguous records still propagate.
        if confirmed_general_rate is not None:
            label = str(confirmed_general_rate).strip().removesuffix("%").strip()
            if label.casefold().replace(" ", "") in {"безндс", "none"}:
                writer.sales_vat_source = "explicit_no_vat"
                return "БезНДС"
            if label and label.replace(".", "", 1).isdigit() and number(label, "НДС продавца") == Decimal(_general_rate(document_date)):
                writer.sales_vat_source = "explicit_general_rate"
                return "Общая"
        raise WriteError("Нет настроек НДС продавца на дату документа. Уточните учётную политику организации в 1С. "
                         "Если сотрудник подтвердил общую ставку или «Без НДС» для этой продажи, передайте это явно в tax.default_rate.")
    if guid(record["Организация_Key"]) != guid(org):
        raise WriteError("Настройки НДС принадлежат другой организации.")
    exempt = record["ПрименяетсяОсвобождениеОтУплатыНДС"]
    mode = record["СтавкаНалогообложенияПриУСН"]
    if type(exempt) is not bool or (not exempt and mode not in {"Общая", "ПониженнаяУСН", "ОбщаяУСН"}):
        raise WriteError("Неоднозначные настройки НДС продавца на дату документа.")
    writer.sales_vat_source = "onec_policy"
    return "БезНДС" if exempt else mode


def sales_rate(writer, policy, category, document_date, rate_lookup=None):
    if category not in CATEGORIES:
        raise WriteError("У товара не заполнен поддерживаемый вид ставки НДС. Уточните карточку в 1С.")
    if policy == "БезНДС" or category == "БезНДС":
        hint = "Без НДС"
    elif category == "Нулевая":
        hint = "0"
    elif policy in {"ПониженнаяУСН", "ОбщаяУСН"}:
        hint = "5" if policy == "ПониженнаяУСН" else "7"
    elif category == "Пониженная":
        hint = "10"
    else:
        # Ordinary domestic sales; historical rates must not be picked by max(rate).
        hint = _general_rate(document_date)
    return rate_lookup(hint=hint) if rate_lookup else _rate(writer, hint=hint)


def _set_checked(body, field, value):
    if field in body and body[field] != value:
        raise WriteError(f"Реквизит «{field}» противоречит выбранной операции или расчёту НДС.")
    body[field] = value


def _trade_header(writer, entity, body, intent):
    if entity in OPERATIONS:
        _set_checked(body, "ВидОперации", OPERATIONS[entity])
    # Purchase cost treatment is separate from supplier VAT and from price-includes-VAT.
    org = writer.active(ORG, ["НДСВключатьВСтоимость"], reference_filter("Ref_Key", body["Организация_Key"]))
    if not org or type(org["НДСВключатьВСтоимость"]) is not bool:
        raise WriteError("Не удалось определить учёт входящего НДС организации.")
    body.setdefault("НДСВключатьВСтоимость", org["НДСВключатьВСтоимость"])
    contract = resolve_contract(writer, entity, body)
    currency = resolve_currency(writer, body, intent, contract)
    if str(currency["Code"]).strip() == "643":
        for field in ("Курс", "Кратность"):
            if field in body and number(body[field], field) != 1:
                raise WriteError("Для рублёвого документа курс и кратность должны быть равны 1.")
            body[field] = 1
    else:
        for field in ("Курс", "Кратность"):
            number(body.get(field), field, positive=True)


def complete_trade(writer, entity, body, intent):
    """One gate for friendly lines AND typed tables; all computed fields enter readback."""
    if entity not in FINANCIAL_DOCUMENTS:
        return
    table = "Расходы" if entity == EXTRA_EXPENSES else "Запасы"
    if not body.get("Организация_Key") or not body.get("Контрагент_Key") or not body.get(table):
        raise WriteError("Укажите организацию, контрагента и позиции документа.")
    tax = intent.get("tax", {})
    if "price_includes_vat" in tax:
        _set_checked(body, "СуммаВключаетНДС", tax["price_includes_vat"])
    if type(body.get("СуммаВключаетНДС")) is not bool:
        raise WriteError("Явно укажите, включён ли НДС в цену (tax.price_includes_vat или СуммаВключаетНДС). Комментарий не задаёт налоговые реквизиты.")
    _trade_header(writer, entity, body, intent)
    policy = seller_policy(writer, body["Организация_Key"], body["Date"],
                           confirmed_general_rate=tax.get("default_rate")) if entity in SALES else None
    from .onec_sales_pricing import complete_sales_prices, manual_discount, PERCENT, DISCOUNT
    complete_sales_prices(writer, entity, body)
    # Cache only within this compilation, never across employees or attempts.
    rates, cards = {}, {}
    def lookup_rate(*, key=None, hint=None):
        cache_key = (key, hint)
        if cache_key not in rates:
            rates[cache_key] = _rate(writer, key=key, hint=hint)
        return rates[cache_key]

    total, vat_total = Decimal(0), Decimal(0)
    taxable = False
    for index, row in enumerate(body[table]):
        line = intent.get("lines", [])[index] if intent.get("lines") else {}
        item_key = stock_item_key(row)
        if item_key not in cards:
            cards[item_key] = writer.active(ITEMS, ["ЕдиницаИзмерения_Key", "ВидСтавкиНДС", "ТипНоменклатуры"], reference_filter("Ref_Key", item_key), folder=False)
        card = cards[item_key]
        if not card or card["ТипНоменклатуры"] not in {"Запас", "Услуга", "Работа"}:
            raise WriteError("Не удалось проверить вид и единицу номенклатуры.")
        if entity == EXTRA_EXPENSES and card["ТипНоменклатуры"] not in {"Услуга", "Работа"}:
            raise WriteError("В дополнительных расходах выберите услугу или работу, например доставку.")
        columns = writer.entities.get(entity + "_" + table)
        if columns and "ТипНоменклатурыЗапас" in columns.field_types:
            _set_checked(row, "ТипНоменклатурыЗапас", card["ТипНоменклатуры"] == "Запас")
        unit = guid(card["ЕдиницаИзмерения_Key"])
        _set_checked(row, "ЕдиницаИзмерения", unit)
        _set_checked(row, "ЕдиницаИзмерения_Type", "StandardODATA." + UNITS)
        quantity = number(row.get("Количество"), "Количество", positive=True)
        price = number(row.get("Цена"), "Цена")
        # Manual discounts preserve the price. Automatic discounts/bonuses remain unsupported.
        for name, value in row.items():
            if name in {PERCENT, DISCOUNT} and entity in TRADE:
                continue
            if ("Скидк" in name or "Акциз" in name) and number(value, name):
                raise WriteError("Автоматические скидки, бонусы и акциз требуют отдельного расчёта. Используйте ручную скидку строки.")
        rate_hint = line.get("vat_rate", tax.get("default_rate"))
        explicit = lookup_rate(key=row.get("СтавкаНДС_Key"), hint=rate_hint) if row.get("СтавкаНДС_Key") or rate_hint is not None else None
        if explicit and row.get("СтавкаНДС_Key") and rate_hint is not None and guid(explicit["Ref_Key"]) != guid(lookup_rate(hint=rate_hint)["Ref_Key"]):
            raise WriteError("Ссылка и процент НДС строки не совпадают.")
        rate = sales_rate(writer, policy, card["ВидСтавкиНДС"], body["Date"], lookup_rate) if policy else explicit
        if rate is None:
            raise WriteError("Укажите ставку каждой закупочной строки из документа. НДС покупателя не заменяет НДС поставщика.")
        if explicit and guid(explicit["Ref_Key"]) != guid(rate["Ref_Key"]):
            raise WriteError("НДС продажи противоречит настройкам продавца на дату документа и виду товара.")
        row["СтавкаНДС_Key"] = guid(rate["Ref_Key"])
        percent = number(rate["Ставка"], "Ставка")
        taxable |= not rate["НеОблагается"]
        if entity in SALES or (entity in TRADE and (PERCENT in row or DISCOUNT in row)):
            from .onec_write_documents import complex_fields
            discount_columns = complex_fields(writer, writer.entities[entity].field_types[table])
            if not {PERCENT, DISCOUNT} <= discount_columns.keys():
                raise WriteError("В строках 1С не опубликованы процент и сумма ручной скидки.")
            amount = manual_discount(row, quantity, price)
        else:
            amount = money(price * quantity)
        if entity in SALES:
            for name in discount_columns:
                if "Скидк" in name and name not in {PERCENT, DISCOUNT}:
                    row[name] = "0"
        _put_amount(row, "Сумма", amount)
        calculated_vat = money(amount * percent / (100 + percent) if body["СуммаВключаетНДС"] else amount * percent / 100)
        if "vat_amount" in line:
            _put_amount(row, "СуммаНДС", number(line["vat_amount"], "НДС из документа"))
        # Preserve a supplier's per-line rounding within one kopeck; no tolerance for 0/none.
        vat = _put_amount(row, "СуммаНДС", calculated_vat, tolerance=CENT if entity in PURCHASES | {EXTRA_EXPENSES} and percent else Decimal(0))
        gross = amount if body["СуммаВключаетНДС"] else amount + vat
        _put_amount(row, "Всего", gross)
        total += gross
        vat_total += vat
        if entity in {"Document_ПриходнаяНакладная", "Document_РасходнаяНакладная"} and card["ТипНоменклатуры"] == "Запас":
            if body.get("СтруктурнаяЕдиница_Key") and row.get("СтруктурнаяЕдиница_Key") and guid(body["СтруктурнаяЕдиница_Key"]) != guid(row["СтруктурнаяЕдиница_Key"]):
                raise WriteError("Склад строки отличается от склада шапки. Выберите один способ заполнения.")
            location = body.get("СтруктурнаяЕдиница_Key") or row.get("СтруктурнаяЕдиница_Key")
            if not location:
                raise WriteError("Для движения запасов укажите склад в шапке или каждой строке.")
    _set_checked(body, "НалогообложениеНДС", "ОблагаетсяНДС" if taxable else "НеОблагаетсяНДС")
    _put_amount(body, "СуммаДокумента", total)
    for key, actual in (("expected_total", total), ("expected_vat", vat_total)):
        if key in tax and number(tax[key], key) != actual:
            raise WriteError("Итоги суммы/НДС не совпадают с исходным документом. Запись остановлена до сверки.")
    if "СуммаНДС" in writer.entities[entity].field_types:
        _put_amount(body, "СуммаНДС", vat_total)
    for field in ("СтоимостьДоставки", "СуммаНДСДоставки"):
        if field in body and number(body[field], field):
            raise WriteError("Доставку включите отдельной согласованной строкой документа.")
    for name, entries in body.items():
        if isinstance(entries, list) and entries and name not in ({"Расходы"} if entity == EXTRA_EXPENSES else {"Запасы", "ДополнительныеРеквизиты"}):
            raise WriteError("Эта табличная часть требует отдельного расчёта итогов.")
    if entity in {"Document_ПриходнаяНакладная", "Document_РасходнаяНакладная"}:
        _set_checked(body, "ПоложениеСклада", "ВШапке" if body.get("СтруктурнаяЕдиница_Key") else "ВТабличнойЧасти")


def require_complete_snapshot(entity, body):
    """Old, not-yet-attempted frozen plans cannot bypass the new financial gate."""
    if entity == EXTRA_EXPENSES:
        from .onec_additional_expenses import require_expense_snapshot
        require_expense_snapshot(body)
        return
    if entity not in TRADE:
        return
    required = {"НалогообложениеНДС", "СуммаВключаетНДС", "СуммаДокумента", "ВалютаДокумента_Key", "Курс", "Кратность"}
    columns = {"СтавкаНДС_Key", "СуммаНДС", "Сумма", "Всего", "Цена", "Количество", "ЕдиницаИзмерения"}
    if not required <= body.keys() or not body.get("Запасы") or any(not columns <= row.keys() for row in body["Запасы"]):
        raise WriteError("Сохранённый план не содержит полного расчёта НДС. Подготовьте новый запрос с налоговыми реквизитами; старый не отправлен.")
    for row in body["Запасы"]:
        stock_item_key(row)
