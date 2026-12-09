"""Validate untrusted proposals before a private review and compile their typed 1C fields."""

import re
from decimal import Decimal


class InvalidIntent(ValueError):
    pass


def _fields(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() <= set(required) | set(optional):
        raise InvalidIntent("Проверьте состав полей запроса.")


def _text(value, maximum=200):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise InvalidIntent("Заполните текстовое поле в пределах указанной длины.")
    if any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF or ord(char) in (0xFFFE, 0xFFFF) for char in value):
        raise InvalidIntent("Поле должно содержать одну строку текста.")
    return value.strip()


def _number(value, *, zero_allowed=False):
    # JSON strings retain the quantity/price shown on the invoice exactly.
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}([.,][0-9]{1,6})?", value):
        raise InvalidIntent("Укажите десятичное число без округления.")
    number = Decimal(value.replace(",", "."))
    if not zero_allowed and not number:
        raise InvalidIntent("Количество должно быть больше нуля.")
    normalized = format(number, "f")
    return normalized.rstrip("0").rstrip(".") if "." in normalized else normalized


def _line(value):
    _fields(value, ("item", "quantity"), ("article", "unit", "price", "vat_rate", "vat_amount", "discount_percent"))
    row = {"item": _text(value["item"]), "quantity": _number(value["quantity"])}
    for name in ("article", "unit", "vat_rate"):
        if name in value:
            row[name] = _text(value[name], 100)
    for name in ("price", "vat_amount", "discount_percent"):
        if name in value:
            row[name] = _number(value[name], zero_allowed=True)
    if Decimal(row.get("discount_percent", "0")) > 100:
        raise InvalidIntent("Ручная скидка должна быть от 0 до 100 процентов.")
    return row


def document_intent(value):
    _fields(value, ("document_type",), ("organization", "counterparty", "source_number", "source_date", "lines", "details", "fields", "tables", "tax", "currency", "purchase_receipts", "allocation_method", "price_setting"))
    intent = {"kind": "document", "document_type": _text(value["document_type"], 100)}
    if "price_setting" in value:
        spec = value["price_setting"]
        _fields(spec, ("purchase_receipt", "price_type", "method"), ("markup_percent", "prices"))
        from .onec_write_connection import guid
        out = {"purchase_receipt": guid(_text(spec["purchase_receipt"], 36)),
               "price_type": _text(spec["price_type"], 160)}
        if spec["method"] not in ("receipt", "markup", "explicit"):
            raise InvalidIntent("Способ заполнения цен: receipt, markup или explicit.")
        out["method"] = spec["method"]
        if ("markup_percent" in spec) != (spec["method"] == "markup") or ("prices" in spec) != (spec["method"] == "explicit"):
            raise InvalidIntent("Для markup укажите только markup_percent, для explicit — только prices; для receipt они не нужны.")
        if "markup_percent" in spec:
            out["markup_percent"] = _number(spec["markup_percent"], zero_allowed=True)
            if Decimal(out["markup_percent"]) > 10000:
                raise InvalidIntent("Наценка должна быть от 0 до 10000 процентов.")
        if "prices" in spec:
            if not isinstance(spec["prices"], list) or not 1 <= len(spec["prices"]) <= 100:
                raise InvalidIntent("Укажите новые цены для 1–100 товарных строк поступления.")
            out["prices"] = []
            for entry in spec["prices"]:
                _fields(entry, ("source_line", "price"))
                if type(entry["source_line"]) is not int or not 1 <= entry["source_line"] <= 1000000:
                    raise InvalidIntent("source_line — положительный номер строки поступления.")
                price = _number(entry["price"], zero_allowed=True)
                if Decimal(price).as_tuple().exponent < -2:
                    raise InvalidIntent("Новая цена должна быть указана с точностью до копейки.")
                out["prices"].append({"source_line": entry["source_line"], "price": price})
            if len({entry["source_line"] for entry in out["prices"]}) != len(out["prices"]):
                raise InvalidIntent("Номер строки в новых ценах нельзя указывать дважды.")
        intent["price_setting"] = out
    if "purchase_receipts" in value:
        from .onec_write_connection import guid
        refs = value["purchase_receipts"]
        if not isinstance(refs, list) or not 1 <= len(refs) <= 10 or not all(isinstance(ref, str) for ref in refs):
            raise InvalidIntent("Выберите от одного до десяти приобретений по ссылкам 1С.")
        refs = [guid(ref) for ref in refs]
        if len(set(refs)) != len(refs):
            raise InvalidIntent("Одно приобретение нельзя указывать дважды.")
        intent["purchase_receipts"] = refs
    if "allocation_method" in value:
        if value["allocation_method"] not in ("amount", "quantity"):
            raise InvalidIntent("Распределение расходов: amount — по стоимости, quantity — по количеству.")
        intent["allocation_method"] = value["allocation_method"]
    for name in ("organization", "counterparty", "source_number", "source_date", "details", "currency"):
        if name in value:
            intent[name] = _text(value[name], 500 if name == "details" else 160)
    if "tax" in value:
        tax = value["tax"]
        _fields(tax, (), ("price_includes_vat", "default_rate", "expected_total", "expected_vat"))
        out = {}
        if "price_includes_vat" in tax:
            if type(tax["price_includes_vat"]) is not bool:
                raise InvalidIntent("Признак включения НДС должен быть логическим.")
            out["price_includes_vat"] = tax["price_includes_vat"]
        if "default_rate" in tax:
            out["default_rate"] = _text(tax["default_rate"], 30)
        for name in ("expected_total", "expected_vat"):
            if name in tax:
                out[name] = _number(tax[name], zero_allowed=True)
        intent["tax"] = out
    lines = value.get("lines", [])
    if not isinstance(lines, list) or len(lines) > 100:
        raise InvalidIntent("В одном документе допускается до 100 строк.")
    if "fields" in value:
        intent["fields"] = _typed_fields(value["fields"])
    if "tables" in value:
        tables = value["tables"]
        if not isinstance(tables, dict) or len(tables) > 10:
            raise InvalidIntent("Допускается до десяти табличных частей.")
        output = {}
        for table, entries in tables.items():
            if not _identifier(table) or not isinstance(entries, list) or not 1 <= len(entries) <= 100:
                raise InvalidIntent("Проверьте название и строки табличной части.")
            output[table] = [_typed_fields(entry) for entry in entries]
        if sum(len(rows) for rows in output.values()) + len(lines) > 100:
            raise InvalidIntent("В одном документе допускается до 100 строк.")
        intent["tables"] = output
    if not (lines or intent.get("details") or intent.get("fields") or intent.get("tables") or intent.get("price_setting")):
        raise InvalidIntent("Добавьте строки документа или описание операции.")
    intent["lines"] = [_line(row) for row in lines]
    return intent


def _identifier(name):
    return isinstance(name, str) and len(name) <= 100 and name.isidentifier() and not name.startswith("_")


def _typed_fields(fields):
    if not isinstance(fields, dict) or len(fields) > 80:
        raise InvalidIntent("Проверьте набор реквизитов 1С.")
    from .onec_write_documents import _protected
    result = {}
    for name, value in fields.items():
        if not _identifier(name) or _protected(name):
            raise InvalidIntent("Нельзя передавать системные реквизиты 1С.")
        if isinstance(value, str):
            result[name] = _text(value, 500)
        elif type(value) is bool or (type(value) is int and abs(value) < 10**18):
            result[name] = value
        else:
            raise InvalidIntent("Передайте числовое значение без округления или текст.")
    return result


def nomenclature_intent(value):
    if isinstance(value, dict) and "items" in value:
        _fields(value, ("items",))
        items = value["items"]
        if not isinstance(items, list) or not 1 <= len(items) <= 10:
            raise InvalidIntent("В одном запросе допускается от 1 до 10 карточек.")
        rows = [_card(item) for item in items]
        from .onec_write_connection import article_key
        keys = {article_key(item.get("article", "")) for item in rows}
        if "" in keys or len(keys) != len(rows):
            raise InvalidIntent("Для каждой позиции укажите отдельный артикул.")
        return {"kind": "nomenclature", "items": rows}
    return _card(value)


def _card(value):
    _fields(value, ("name", "unit"), ("article", "packaging", "group", "item_type", "vat_category", "category", "photo_url", "accounting_category"))
    intent = {"kind": "nomenclature", "name": _text(value["name"]), "unit": _text(value["unit"], 100)}
    for name in ("article", "packaging", "group", "item_type", "vat_category", "category", "accounting_category"):
        if name in value:
            intent[name] = _text(value[name])
    if "photo_url" in value:
        intent["photo_url"] = _text(value["photo_url"], 2000)
        from .onec_nomenclature_enrichment import validate_photo_url
        validate_photo_url(intent["photo_url"])
    return intent
