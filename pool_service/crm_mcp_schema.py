"""Public inputs for the scoped CRM tools on the Service2 v2 endpoint."""
from django.core.exceptions import ValidationError


def fields(properties, *required):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def string(limit, **options):
    return {"type": "string", "maxLength": limit, **options}


def choice(*values):
    return {"type": "string", "enum": list(values)}


ID = {"type": "integer", "minimum": 1, "maximum": 9223372036854775807}
ORG = {"organization_id": ID}
WRITE = {**ORG, "operation_key": string(100, minLength=1, pattern="^[a-z0-9][a-z0-9_-]*$",
    description="Постоянный ключ команды. При повторе запроса используйте тот же ключ и те же данные.")}
PERSON = {"id": ID, "name": string(255), "phone": string(40), "email": string(254)}
CUSTOMER = {**fields({"contact": fields(PERSON), "company": fields({**PERSON, "inn": string(12)})}),
    "description": "Укажите контакт, компанию или оба объекта. Для существующей карточки передайте только id, для новой — имя и известные реквизиты."}
NEXT_ACTION = fields({"title": string(255), "due_at": string(64, format="date-time",
    description="Срок следующего действия с часовым поясом.")}, "title", "due_at")
CARD = fields({
    "work_subject": string(2000), "specialization": string(40), "fulfillment_kind": string(24),
    "object_kind": choice("none", "planned", "pool", "client_object"), "pool_id": ID, "client_object_id": ID,
    "planned_object_name": string(255), "planned_object_address": string(500),
    "amount": string(40, description="Сумма в рублях в виде строки. Укажите также currency и amount_basis."),
    "currency": choice("RUB"), "amount_basis": choice("indicative", "agreed"),
    "expected_decision_at": string(64, format="date-time"),
})


def tool(name, description, schema, *, write=False):
    return {"name": name, "description": description, "inputSchema": schema, "annotations": {
        "readOnlyHint": not write, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}}


TOOLS = {item["name"]: item for item in (
    tool("list_crm_organizations", "Организации, в которых сотрудник может работать с CRM.", fields({})),
    tool("list_crm_pipelines", "Действующие воронки, доступные для создания сделки.", fields(ORG, *ORG)),
    tool("search_crm_records", "Поиск доступных карточек перед созданием или добавлением комментария. До 20 совпадений.",
         fields({**ORG, "kind": choice("lead", "deal", "contact", "company"), "query": string(160, minLength=3)},
                *ORG, "kind", "query")),
    tool("create_crm_contact", "Создать контакт или компанию в справочнике. При передаче обоих сохранить также их связь.",
         fields({**WRITE, "customer": CUSTOMER}, *WRITE, "customer"), write=True),
    tool("create_crm_lead", "Создать лид в рабочей CRM и его первую задачу. Для известного клиента передайте ID из справочника.",
         fields({**WRITE, "title": string(255), "need": string(10000), "client_id": ID, "contact_id": ID,
                 "direction": choice("construction", "service", "retail", "tender"), "location": string(255),
                 "acquisition_source": string(80), "first_contact_channel": string(40),
                 "responsible_id": ID, "next_action": NEXT_ACTION}, *WRITE, "title", "need", "next_action"), write=True),
    tool("create_crm_deal", "Создать сделку на первом этапе воронки, связать заказчика и поставить первую задачу. Сначала проверьте дубли.",
         fields({**WRITE, "title": string(255), "pipeline_id": ID, "customer": CUSTOMER,
                 "card_fields": CARD, "responsible_id": ID, "next_action": NEXT_ACTION},
                *WRITE, "title", "pipeline_id", "customer", "next_action"), write=True),
    tool("add_crm_comment", "Добавить комментарий в видимый лид или сделку по текущей версии карточки.",
         fields({**WRITE, "kind": choice("lead", "deal"), "record_id": ID,
                 "expected_revision": {**ID, "minimum": 0}, "body": string(4000, minLength=1)},
                *WRITE, "kind", "record_id", "expected_revision", "body"), write=True),
)}


def validate_input(value, schema):
    """Enforce the advertised closed object shapes before calling domain validators."""
    kind = schema["type"]
    if kind == "object" and type(value) is dict:
        properties = schema["properties"]
        if set(schema["required"]) <= value.keys() <= properties.keys():
            for key, part in value.items():
                validate_input(part, properties[key])
            return
    elif kind == "integer" and type(value) is int:
        if schema["minimum"] <= value <= schema["maximum"]:
            return
    elif kind == "string" and isinstance(value, str):
        if (schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 65536)
                and ("enum" not in schema or value in schema["enum"])):
            return
    raise ValidationError("Проверьте обязательные поля, типы и допустимые значения запроса CRM.")
