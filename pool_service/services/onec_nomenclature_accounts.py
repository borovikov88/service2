"""Stock accounting defaults come from an explicitly selected live 1C category."""
from .onec_write_connection import ITEMS, WriteError, guid, reference_filter, text_filter
from .onec_trade_tax import TRADE

CATEGORIES = "Catalog_КатегорииНоменклатуры"
EMPTY = "00000000-0000-0000-0000-000000000000"
ACCOUNT_FIELDS = ("СчетУчетаЗапасов_Key", "СчетУчетаЗатрат_Key")


def stock_accounts(card):
    values = {}
    for field in ACCOUNT_FIELDS:
        value = card.get(field)
        if not value or guid(value) == EMPTY:
            raise WriteError("У товара или категории не заполнены счета учёта запасов и затрат. "
                             "Выберите категорию с настроенным учётом; накладная не записана.")
        values[field] = guid(value)
    return values


def category_accounts(writer, name):
    for entity in (ITEMS, CATEGORIES):
        if any(writer.schema(entity, ACCOUNT_FIELDS).field_types[field] != "Edm.Guid" for field in ACCOUNT_FIELDS):
            raise WriteError("Схема счетов учёта товара отличается от ожидаемой.")
    row = writer.active(CATEGORIES, ["Description", "ТипНоменклатурыПоУмолчанию", *ACCOUNT_FIELDS],
                        text_filter("Description", name), folder=False)
    if not row or row["ТипНоменклатурыПоУмолчанию"] != "Запас":
        raise WriteError("Для счетов учёта выберите существующую товарную accounting_category типа «Запас».")
    return {"category_ref": guid(row["Ref_Key"]), "category_name": row["Description"],
            "values": stock_accounts(row)}


def verify_category_accounts(writer, approved):
    current = category_accounts(writer, approved["category_name"])
    if current != approved:
        raise WriteError("Источник или счета учёта категории изменились после согласования. Запись остановлена.")


def verify_trade_accounts(writer, entity, body):
    """Check orders as well as invoices before their first POST.

    Orders may later become invoices in the 1C UI, outside the MCP invoice
    checks. An uncertain POST must still reconcile the original document.
    """
    if entity not in TRADE:
        return
    from .onec_trade_items import stock_item_key
    for key in dict.fromkeys(stock_item_key(row) for row in body.get("Запасы", [])):
        card = writer.active(ITEMS, ["Description", "ТипНоменклатуры", *ACCOUNT_FIELDS], reference_filter("Ref_Key", key), folder=False)
        if not card:
            raise WriteError("Товар документа недоступен для проверки счетов учёта.")
        if card["ТипНоменклатуры"] == "Запас":
            try:
                stock_accounts(card)
            except WriteError:
                raise WriteError(f"У товара «{card['Description']}» не заполнены счета учёта запасов или затрат. "
                                 "Заполните их в карточке 1С; документ не записан.") from None
