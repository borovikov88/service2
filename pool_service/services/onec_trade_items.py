"""Item references in UNF stock rows: direct GUID or typed catalog reference."""
from .onec_write_connection import ITEMS, WriteError, guid


ITEM_TYPE = "StandardODATA." + ITEMS


def stock_item_fields(columns, key):
    """Use exactly the reference shape declared by the document's row type."""
    key = guid(key)
    if columns.get("Номенклатура_Key") == "Edm.Guid" and not {
        "Номенклатура", "Номенклатура_Type"
    } & columns.keys():
        return {"Номенклатура_Key": key}
    if ("Номенклатура_Key" not in columns and columns.get("Номенклатура") == "Edm.String"
            and columns.get("Номенклатура_Type") == "Edm.String"):
        return {"Номенклатура": key, "Номенклатура_Type": ITEM_TYPE}
    raise WriteError("Не удалось определить однозначный вид ссылки на номенклатуру в строках документа.")


def stock_item_key(row):
    """A compound stock item must still name the nomenclature catalog only."""
    if "Номенклатура_Key" in row:
        if {"Номенклатура", "Номенклатура_Type"} & row.keys():
            raise WriteError("Номенклатура строки указана двумя разными способами.")
        return guid(row["Номенклатура_Key"])
    if row.get("Номенклатура_Type") != ITEM_TYPE:
        raise WriteError("Для номенклатуры строки укажите ссылку на справочник номенклатуры 1С.")
    return guid(row.get("Номенклатура"))
