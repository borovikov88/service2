"""Personal approval and MCP entry points for unposted writes to the existing Fresh base."""
import json
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.template.loader import render_to_string
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from pool_service import onec_diagnostic_mcp_views as transport
from pool_service.operations_mcp_auth import (
    ONEC_DRAFTS, ONEC_DRAFTS_CONNECTION_SCOPES, OperationsMcpOAuthError,
    authenticate_bearer_header, is_enabled, protected_resource_metadata_url,
)
from pool_service.services import onec_draft_requests as drafts
from pool_service.services import onec_write_requests as writes
from pool_service.services.onec_write_connection import WriteError
from pool_service.services.onec_draft_intent import InvalidIntent
from pool_service.services import onec_chat_identity as chat_identity
from pool_service.onec_chat_views import LEGACY_WIDGET_URI, PREVIOUS_WIDGET_URI, WIDGET_URI, confirmation_origin, confirmation_url


MCP_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = transport.SUPPORTED_PROTOCOL_VERSIONS | {MCP_PROTOCOL_VERSION}
CHAT_WORKFLOW_INSTRUCTIONS = (
    " Keep document and catalog operations in MCP. A validation error, unsupported document profile, "
    "or denied operation is not a request for browser login. Report the exact blocker in chat and "
    "resolve the reported data or configuration issue. Do not switch to a browser, ask for a Service2/1C "
    "login or password, or reconnect the app to work around an MCP error. Only an explicit OAuth "
    "challenge or confirmation_required calls for its corresponding connection or chat-consent flow. "
    "If a write result is uncertain, reconcile the same MCP request; never create a replacement "
    "document through another route. For a missing Russian company or sole proprietor, use "
    "request_counterparty with requisites from the supplied invoice/contract. Show all fields and "
    "their source, ask for missing required facts, then use create_1c_counterparty only after explicit "
    "approval in this chat. Never invent tax IDs, addresses or contact details. Reuse an existing "
    "counterparty by INN/KPP. Use the returned document_counterparty when creating its order."
)
CHAT_BLOCKED_GUIDANCE = (
    "Этот ответ не запрашивает вход в веб-кабинет. Сообщите указанную причину в чате и устраните её "
    "через MCP или настройку сервиса. Не переходите в браузер, не запрашивайте логин/пароль Service2 "
    "или 1С и не переподключайте приложение для обхода отказа. При неизвестном результате записи "
    "сверяйте тот же запрос MCP; не создавайте документ повторно другим способом."
)


def _obj(properties, required):
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def _text(length):
    return {"type": "string", "minLength": 1, "maxLength": length}


KIND_TO_TOOL = {"document": "prepare_document", "nomenclature": "request_nomenclature"}
TICKET = {"type": "string", "pattern": "^[A-Za-z0-9_-]{43}$"}
NUMBER = {"type": "string", "pattern": "^[0-9]{1,12}([.,][0-9]{1,6})?$"}
LINE = _obj({"item": _text(200), "article": _text(100), "quantity": NUMBER,
             "price": {**NUMBER, "description": "Цена до скидки. Для продажи можно не передавать: сервер возьмёт розничную цену из 1С на дату документа; переданную цену сверит с прайсом."},
             "discount_percent": {**NUMBER, "description": "Ручная скидка строки от 0 до 100 процентов. Не уменьшайте price на скидку; сумму скидки и НДС после неё рассчитывает сервер."},
             "unit": _text(100), "vat_rate": _text(30), "vat_amount": NUMBER},
            ["item", "quantity"])
CREATE_TOOLS = {"document": "create_1c_document", "nomenclature": "create_1c_nomenclature"}
DESCRIPTIONS = {
    "document": "Подготовить непроведённый документ по тексту или счёту. Уточнить неоднозначные позиции, единицы, суммы и НДС. Для заказа доступны lines либо точные реквизиты fields и tables из схемы 1С.",
    "nomenclature": "Только по явному поручению создать отсутствующие по артикулу карточки. Передать одну карточку или items из 1–10 карточек для личного подтверждения. Не вызывать автоматически из заказа.",
}
CARD_FIELDS = {"name": _text(200), "unit": _text(100), "article": _text(200), "packaging": _text(200), "group": _text(200), "item_type": {"type": "string", "enum": ["Запас", "Услуга", "Работа"]},
               "category": {**_text(200), "description": "Точное название товарной категории из list_nomenclature_categories; если подходящей нет — название новой. Это не группа и не категория НДС."},
               "accounting_category": {**_text(200), "description": "Существующая категория типа Запас с заполненными счетами запасов и затрат. По умолчанию используется category; для новой категории или категории без счетов укажите подходящий источник учёта. Источник и счета входят в согласование."},
               "photo_url": {**_text(2000), "description": "Прямая публичная HTTPS-ссылка на фото именно этого артикула у производителя или поставщика. JPEG/PNG/WebP; не ссылка на страницу товара."},
               "vat_category": {"type": "string", "enum": ["Общая", "Пониженная", "Нулевая", "БезНДС"]}}
CARD = _obj(CARD_FIELDS, ["name", "unit", "article", "vat_category"])
COUNTERPARTY = _obj({
    "name": _text(100), "full_name": _text(250),
    "party_type": {"type": "string", "enum": ["ЮридическоеЛицо", "ИндивидуальныйПредприниматель"]},
    "inn": {**_text(12), "description": "ИНН из источника: 10 цифр у организации, 12 у ИП."},
    "kpp": {**_text(9), "description": "Обязателен для организации; у ИП не заполняется."},
    "role": {"type": "string", "enum": ["Покупатель", "Поставщик", "ПокупательИПоставщик"]},
    "legal_address": {**_text(500), "description": "Полный юридический адрес в РФ из источника. Не придумывать адрес или идентификаторы ФИАС."},
    "person_name": {**_text(150), "description": "ФИО предпринимателя, обязательно только для ИП."},
    "ogrn": _text(15), "phone": _text(80), "email": _text(254),
    "source": {**_text(500), "description": "Документ/сообщение, из которого взяты реквизиты: название, номер и дата при наличии."},
}, ["name", "full_name", "party_type", "inn", "role", "legal_address", "source"])
TYPED_FIELDS = {"type": "object", "maxProperties": 80, "additionalProperties": {"type": ["string", "boolean", "integer"]}}
SCHEMAS = {
    "document": _obj({"ticket": TICKET, "document_type": _text(100), "organization": _text(160),
                      "counterparty": _text(160), "source_number": _text(160), "source_date": _text(160),
                      "lines": {"type": "array", "maxItems": 100, "items": LINE}, "details": _text(500),
                      "currency": _text(10),
                      "price_setting": _obj({
                          "purchase_receipt": {"type": "string", "format": "uuid", "description": "Ref_Key одного проведённого поступления (ПриходнаяНакладная)."},
                          "price_type": {**_text(160), "description": "Точное название или Ref_Key действующего статического вида цены из 1С."},
                          "method": {"type": "string", "enum": ["receipt", "markup", "explicit"],
                              "description": "receipt — фактическая стоимость строки поступления / количество, с НДС согласно виду цены; markup — та же база плюс заданная наценка; explicit — явные новые цены. Расчётные цены округляются до копеек. Допрасходы не включаются."},
                          "markup_percent": {**NUMBER, "description": "Только для markup: наценка от 0 до 10000 процентов."},
                          "prices": {"type": "array", "minItems": 1, "maxItems": 100,
                              "items": _obj({"source_line": {"type": "integer", "minimum": 1, "maximum": 1000000}, "price": NUMBER}, ["source_line", "price"]),
                              "description": "Только для explicit: цена каждой товарной строки поступления с точностью до копейки, в валюте и режиме НДС выбранного вида цены."},
                      }, ["purchase_receipt", "price_type", "method"]),
                      "purchase_receipts": {"type": "array", "minItems": 1, "maxItems": 10,
                          "items": {"type": "string", "format": "uuid"},
                          "description": "Только для ДополнительныеРасходы: Ref_Key проведённых приобретений (ПриходнаяНакладная). Все товары загружаются из 1С; одна организация и валюта."},
                      "allocation_method": {"type": "string", "enum": ["amount", "quantity"],
                          "description": "Распределение дополнительных расходов: amount — по стоимости товаров с НДС (по умолчанию), quantity — по количеству."},
                      "tax": _obj({"price_includes_vat": {"type": "boolean"}, "default_rate": {**_text(30),
                                   "description": "Общая ставка строк. Если настройки НДС продавца успешно прочитаны, но записи на дату продажи нет, здесь можно явно передать подтверждённое сотрудником «Без НДС» либо общую ставку: 20% для 2019–2025 годов или 22% с 2026 года. Не угадывайте режим по пустому регистру; 0% не равно «Без НДС». Настройки 1С имеют приоритет; для пониженной категории товара укажите соответствующую lines[].vat_rate."},
                                   "expected_total": NUMBER, "expected_vat": NUMBER}, []),
                      "fields": TYPED_FIELDS, "tables": {"type": "object", "maxProperties": 10,
                      "additionalProperties": {"type": "array", "maxItems": 100, "items": TYPED_FIELDS}}},
                     ["ticket", "document_type"]),
    "nomenclature": {**_obj({"ticket": TICKET, **CARD_FIELDS,
                             "items": {"type": "array", "minItems": 1, "maxItems": 10, "items": CARD}}, ["ticket"]),
                     "oneOf": [{"required": ["name", "unit", "article", "vat_category"]}, {"required": ["items"]}]},
}


def _review_url(request, name, **kwargs):
    return request.build_absolute_uri(reverse(name, kwargs=kwargs))


def _connected_tools():
    document = {**SCHEMAS["document"], "properties": dict(SCHEMAS["document"]["properties"]), "required": ["document_type"]}
    document["properties"].pop("ticket")
    cards = {**SCHEMAS["nomenclature"], "properties": dict(SCHEMAS["nomenclature"]["properties"]), "required": []}
    cards["properties"].pop("ticket")
    confirm = _obj({"request_id": {"type": "string", "format": "uuid"}}, ["request_id"])
    if chat_identity.enabled():
        confirm["properties"]["confirmation_digest"] = _text(64)
        confirm["required"].append("confirmation_digest")
    definitions = (
        ("create_1c_document", "Создать непроведённый документ с пустым автором и проверить фактический ответ 1С. Уточнить неоднозначные позиции перед записью. Если 1С заполнила автора, сообщить об этом; не обещать автоматическое назначение первого сотрудника.", document, True, True),
        ("request_nomenclature", DESCRIPTIONS["nomenclature"], cards, False, True),
        ("create_1c_nomenclature", "Записать подтверждённые сотрудником карточки. Использовать request_id из результата подготовки.", confirm, True, True),
    )
    tools = [{"name": name, "description": description, "inputSchema": schema,
             "securitySchemes": [{"type": "oauth2", "scopes": [ONEC_DRAFTS.scope]}],
             "annotations": {"readOnlyHint": False, "destructiveHint": False,
                             "idempotentHint": idempotent, "openWorldHint": external}}
            for name, description, schema, idempotent, external in definitions]
    if chat_identity.enabled():
        tools[0]["description"] = "Создать непроведённый документ с автором, подтверждённым для текущего чата. Уточните состав в чате перед записью. Для торговых документов и ДополнительныеРасходы обязательны валюта и признак включения НДС в цену. НДС закупки передайте структурированно в tax/lines или tables; НДС продажи определяется по организации на дату и карточке товара. Для доставки и прочих дополнительных расходов: document_type=ДополнительныеРасходы, purchase_receipts — ссылки на приобретения, lines — услуги/работы с ценами и НДС; allocation_method задаёт распределение по стоимости или количеству. Товары и связь с приобретением заполняются автоматически, tables.Запасы передавать нельзя. Альтернатива lines — tables.Расходы. Для установки цен: document_type=УстановкаЦенНоменклатуры, price_setting с purchase_receipt, price_type и method. Товары, характеристики, единицы и основание берутся из поступления; выберите вид цены и способ (из поступления, наценка или явные цены), не передавайте lines/tables/tax/currency. Допрасходы автоматически не включаются. Действующие цены изменятся только после ручного проведения в 1С. Суммы, распределение и новые цены проверяются до и после записи, tax.expected_total/expected_vat сверяют счёт. Комментарий не задаёт НДС. Автор из текста не принимается."
        tools[1]["description"] = "Подготовить явно запрошенные новые карточки. Для нового товара обязательны category и photo_url: сначала прочитайте list_nomenclature_categories, подберите подходящую существующую категорию по назначению товара; только при отсутствии подходящей предложите новую. Найдите фото точного артикула у производителя или поставщика; не выдумывайте ссылку. Покажите в чате фото, источник, категорию и отдельно отметьте создание новой категории. Все они входят в единое согласование карточек. Обязательна vat_category: Общая, Пониженная, Нулевая или БезНДС — это налоговая категория, не товарная. item_type: Запас (по умолчанию), Услуга или Работа. Уже существующие карточки не изменяются."
        tools[2]["description"] = "Создать карточки только после явного согласования в этом чате. Передайте request_id и confirmation_digest неизменными из подготовки."
        tools[0]["description"] += " Для заказа покупателя и реализации Цена всегда розничная из регистра цен 1С на дату документа. Не берите цену из прежних продаж и не уменьшайте её на скидку. Можно опустить lines[].price: сервер заполнит её; переданная цена должна совпасть с прайсом. Согласованную ручную скидку передавайте отдельно как lines[].discount_percent; в tables — ПроцентСкидкиНаценки. Сервер сохраняет розничную Цену, процент и СуммаСкидкиНаценки, рассчитывает итог и НДС после скидки и сверяет запись. При отсутствии актуальной цены запись остановится. Вид цены — Розничная цена, валюта и режим НДС должны совпадать с документом."
        tools[0]["description"] += " Для приобретения и реализации проверяются счета учёта товаров и подбирается единственный незавершённый заказ той же организации, контрагента, договора и валюты с точным составом. Для частичной поставки, неоднозначности или уже существующих накладных укажите выбранный fields.Заказ (Ref_Key) и fields.Заказ_Type (StandardODATA.Document_ЗаказПоставщику либо StandardODATA.Document_ЗаказПокупателя), сверив остаток поставки. Связи в шапке, основании и строках заполняются и проверяются сервером."
        tools[0]["description"] += " Если расчёты контрагента требуют договора, а fields.Договор_Key не передан, сервер подберёт единственный действующий договор этого контрагента и организации и сверит валюту. Несколько договоров требуют явного выбора; новые договоры этим вызовом не создаются. При подтверждённом доступе ошибки реквизитов и НДС исправляйте в исходном запросе без повторного входа. Для продажи без записи настройки НДС можно использовать tax.default_rate=Без НДС только после явного подтверждения сотрудника."
        tools[1]["description"] += " Счета запасов и затрат берутся из category; если категория новая или её счета пусты, передайте accounting_category — подходящую существующую товарную категорию с настроенным учётом. Покажите источник учёта вместе с карточкой: он входит в подтверждение."
        tools.insert(0, {"name": "get_chat_identity", "description": "Начните с этого инструмента в каждом новом чате. Возвращает имя подтверждённого сотрудника или переход «Открыть Service2» с возвратом в текущий чат. Сотрудник проверяет имя и нажимает «Разрешить доступ» только в Service2; после возвращения проверьте статус снова. Подтверждение не создаёт документы.",
            "inputSchema": _obj({}, []), "securitySchemes": [{"type": "oauth2", "scopes": [ONEC_DRAFTS.scope]}],
            "_meta": {"ui": {"resourceUri": WIDGET_URI, "visibility": ["model", "app"]},
                "openai/outputTemplate": WIDGET_URI, "openai/widgetAccessible": True},
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}})
        tools.append({"name": "list_nomenclature_categories", "description": "Прочитать товарные категории 1С перед подбором категории нового товара. Без query — до 100 категорий, query сужает поиск по части названия. При truncated уточните query. Подберите категорию по назначению и типу товара; новая нужна только при отсутствии подходящей.",
            "inputSchema": _obj({"query": _text(100)}, []), "securitySchemes": [{"type": "oauth2", "scopes": [ONEC_DRAFTS.scope]}],
            "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}})
        for name, description, schema, idempotent in (
            ("request_counterparty", "Подготовить нового российского контрагента по реквизитам из счёта, договора или сообщения сотрудника. Проверяет ИНН/КПП и наличие карточки; не пишет в 1С. Обязательны короткое и полное название, тип, ИНН, роль, юридический адрес и источник; для юрлица — КПП, для ИП — ФИО. ОГРН, телефон и email заполните, если есть в источнике. Покажите все реквизиты, источник и найденную карточку сотруднику, затем получите явное согласие в этом чате. Недостающие сведения уточните, не выдумывайте. Расчёты новой карточки ведутся по документам и заказам без обязательного договора. Банковские счета и договоры этим инструментом не создаются.", COUNTERPARTY, False),
            ("create_1c_counterparty", "Создать контрагента только после согласования показанных реквизитов в этом чате. Передайте request_id и confirmation_digest из request_counterparty без изменений. Существующую карточку не изменяет; повтор сверяет ту же запись. Используйте document_counterparty из результата для заказа.", confirm, True),
        ):
            tools.append({"name": name, "description": description, "inputSchema": schema,
                "securitySchemes": [{"type": "oauth2", "scopes": [ONEC_DRAFTS.scope]}],
                "annotations": {"readOnlyHint": False, "destructiveHint": False,
                                "idempotentHint": idempotent, "openWorldHint": True}})
    for tool in tools:
        tool.setdefault("_meta", {})["securitySchemes"] = tool["securitySchemes"]
        if tool["name"] != "get_chat_identity":
            tool["_meta"]["ui"] = {"visibility": ["model"]}
            if chat_identity.enabled():
                tool["description"] += " При ошибке сообщите её причину в чате; не переходите к входу в веб-кабинет и не запрашивайте логин/пароль."
    return tools


def _auth_challenge(*, error):
    scopes = " ".join(ONEC_DRAFTS_CONNECTION_SCOPES)
    return (f'Bearer resource_metadata="{protected_resource_metadata_url(ONEC_DRAFTS)}", '
            f'scope="{scopes}", error="{error}", '
            'error_description="Connect Rovik to access 1C drafts"')


def _connected_call(request, tool, arguments, authenticated, metadata=None):
    if not authenticated:
        return {**_result("Подключите Ровик для работы с черновиками 1С.", error=True),
                "_meta": {"mcp/www_authenticate": [_auth_challenge(error="insufficient_scope")]}}
    try:
        if chat_identity.enabled():
            identity, actor = chat_identity.begin(authenticated, metadata)
            if not actor:
                url = confirmation_url(chat_identity.confirmation_token(identity))
                # A connected account already has the base OAuth permission.
                # Confirm this exact chat without asking the host to replace its token.
                return {**_result(
                    "Выберите «Открыть Service2» в приложении этого чата. "
                    "На странице проверьте своё имя и нажмите «Разрешить доступ». "
                    "Service2 вернёт вас по адресу, переданному ChatGPT. "
                    f"Если элемент приложения не появился, используйте [обычную ссылку]({url}) "
                    "и вернитесь в этот чат вручную. Если ссылка истекла, запросите новую в этом чате. "
                    "Документы ещё не созданы.",
                    error=tool != "get_chat_identity"),
                    "structuredContent": {"status": "confirmation_required", "confirmation_url": url,
                        "expires_at": identity.challenge_expires_at.isoformat()}}
            authenticated = actor
            if tool == "get_chat_identity" and not arguments:
                _key, name = chat_identity.mapped_author(identity.user_id, identity.organization_id)
                return {**_result("Сотрудник подтверждён: " + name),
                        "structuredContent": {"status": "confirmed", "employee_name": name}}
        if tool == "create_1c_document":
            outcome = writes.create_document(authenticated, arguments)
        elif tool == "list_nomenclature_categories" and chat_identity.enabled():
            from .services.onec_nomenclature_enrichment import list_categories
            outcome = list_categories(authenticated, arguments)
        elif tool == "request_counterparty" and chat_identity.enabled():
            from .services.onec_counterparties import prepare
            outcome = prepare(authenticated, arguments)
        elif (tool == "create_1c_counterparty" and chat_identity.enabled()
                and set(arguments) == {"request_id", "confirmation_digest"}):
            outcome = writes.create_chat_cards(authenticated, arguments["request_id"],
                arguments["confirmation_digest"], kind="counterparty")
        elif tool == "request_nomenclature":
            if chat_identity.enabled():
                outcome = writes.prepare_chat_cards(authenticated, arguments)
            else:
                row_id = writes.prepare_cards(authenticated, arguments)
                url = _review_url(request, "onec_drafts_detail", pk=row_id)
                outcome = {"request_id": str(row_id), "review_url": url}
        elif (tool == "create_1c_nomenclature" and chat_identity.enabled()
                and set(arguments) == {"request_id", "confirmation_digest"}):
            outcome = writes.create_chat_cards(authenticated, arguments["request_id"], arguments["confirmation_digest"])
        elif tool == "create_1c_nomenclature" and not chat_identity.enabled() and set(arguments) == {"request_id"}:
            outcome = writes.create_cards(authenticated, arguments["request_id"])
        else:
            return _result("Неизвестный инструмент или неверные аргументы.", error=True)
        if chat_identity.enabled():
            chat_identity.validate(authenticated)
    except (drafts.DraftUnavailable, WriteError, InvalidIntent) as exc:
        message = str(exc) or "Запрос недоступен для этого сотрудника."
        if chat_identity.enabled():
            return {**_result(message + "\n\n" + CHAT_BLOCKED_GUIDANCE, error=True),
                    "structuredContent": {"status": "operation_blocked", "message": message,
                        "next_action": "resolve_reported_issue_in_chat"}}
        return _result(message, error=True)
    failed = any(item["status"] in {"unconfirmed", "author_not_empty", "author_mismatch"} for item in outcome.get("results", []))
    images = outcome.pop("_image_content", [])
    result = {**_result(json.dumps(outcome, ensure_ascii=False), error=failed), "structuredContent": outcome}
    result["content"].extend(images)
    if failed and chat_identity.enabled():
        result["content"].append({"type": "text", "text": CHAT_BLOCKED_GUIDANCE})
    return result


def _tools(request):
    start = _review_url(request, "onec_drafts_home")
    tools = []
    for kind, name in KIND_TO_TOOL.items():
        for tool, description, schema, external in (
            (name, f"{DESCRIPTIONS[kind]} Личный код из {start}", SCHEMAS[kind], kind == "nomenclature"),
            (CREATE_TOOLS[kind], "Записать в рабочую 1С по ранее подтверждённому личному коду. "
             "Сообщать только подтверждённые ссылки и номера. При неполном результате перечислить строки.",
             _obj({"ticket": TICKET}, ["ticket"]), True),
        ):
            tools.append({"name": tool, "description": description, "inputSchema": schema,
                          "securitySchemes": [{"type": "noauth"}], "annotations": {"readOnlyHint": False,
                          "destructiveHint": False, "idempotentHint": True, "openWorldHint": external}})
    return tools


def _result(text, *, error=False):
    return {"content": [{"type": "text", "text": text}], "isError": error}


@transaction.non_atomic_requests
@csrf_exempt
@never_cache
def onec_drafts_mcp(request):
    connected = is_enabled(ONEC_DRAFTS)
    authenticated = None
    requested_version = request.headers.get("MCP-Protocol-Version")
    version = requested_version if requested_version in SUPPORTED_PROTOCOL_VERSIONS else MCP_PROTOCOL_VERSION
    if not drafts.target_organization():
        raise Http404
    origin = request.headers.get("Origin")
    if origin and origin not in {"https://chatgpt.com", f"https://{request.get_host()}"}:
        return transport._mcp_empty(status=403, protocol_version=version)
    if request.method != "POST":
        response = transport._mcp_empty(status=204 if request.method == "OPTIONS" else 405, protocol_version=version)
        response["Allow"] = "POST, OPTIONS"
        return response
    if connected and request.headers.get("Authorization"):
        try:
            authenticated = authenticate_bearer_header(request.headers["Authorization"], ONEC_DRAFTS)
        except OperationsMcpOAuthError:
            response = transport._mcp_empty(status=401, protocol_version=version)
            response["WWW-Authenticate"] = _auth_challenge(error="invalid_token")
            return response
    body, invalid = transport._require_json_mcp_request(request, protocol_version=version)
    if invalid:
        return invalid
    request_id, method, params = body.get("id"), body["method"], body.get("params", {})
    if "id" not in body and method.startswith("notifications/"):
        return transport._mcp_empty(status=202, protocol_version=version)
    def reply(result):
        return transport._mcp_response(transport._jsonrpc_result(request_id, result), protocol_version=version)
    def error(code, message, data=None):
        payload = transport._jsonrpc_error(request_id, code, message)
        if data is not None:
            payload["error"]["data"] = data
        return transport._mcp_response(payload, protocol_version=version)
    if type(request_id) not in (str, int) or not isinstance(params, dict):
        return error(-32600, "Invalid request")
    if method == "initialize":
        if not isinstance(params.get("protocolVersion"), str) or not isinstance(params.get("clientInfo"), dict) or not isinstance(params.get("capabilities"), dict):
            return error(-32602, "Invalid initialize params")
        version = params["protocolVersion"] if params["protocolVersion"] in SUPPORTED_PROTOCOL_VERSIONS else MCP_PROTOCOL_VERSION
        if connected:
            if chat_identity.enabled():
                return reply({"protocolVersion": version, "serverInfo": {"name": "rovik-onec-drafts", "version": "5.6"},
                    "capabilities": {"tools": {}, "resources": {}},
                    "instructions": "Call get_chat_identity at the start of every chat and after returning from Service2 consent. Identity is bound to this conversation, never infer it from names in messages. For confirmation_required, direct the employee to Open Service2 in the tool's UI; it uses the host-provided return URL. Consent is given once on the Service2 page, not by opening it. Do not duplicate the UI with a Markdown link unless the UI is unavailable or the employee requests it; then show the returned confirmation_url unchanged and explain that a plain link requires a manual return. A component timeout means the UI is unavailable. Use the existing unexpired link for this same chat. Never construct a conversation URL from openai/session. OAuth connects the app initially; chat consent does not reconnect it. Do not reconnect an already connected account for chat confirmation, open the private link with browsing tools, or confirm on the employee's behalf. After they return, call get_chat_identity again; only status confirmed permits document work. Once confirmed, discuss all documents and catalog items in ChatGPT. create_1c_document creates unposted documents with the verified employee author. For missing items explicitly requested by the employee, call request_nomenclature, show the exact proposed cards in chat, then after explicit approval call create_1c_nomenclature with the returned request_id and confirmation_digest. Never post, invent missing fields, or change the author from chat text. Report actual readback results." + CHAT_WORKFLOW_INSTRUCTIONS})
            return reply({"protocolVersion": version, "serverInfo": {"name": "rovik-onec-drafts", "version": "3.0"},
                          "capabilities": {"tools": {}},
                          "instructions": "Create unposted documents with create_1c_document. Report the observed author_empty and author_ref_key; author_not_empty means a document exists but its author is already populated. Never claim that the first staff save or post sets the author: native 1C behavior requires separate verification. Never post documents or automatically create missing items. For explicitly requested catalog items use request_nomenclature, show the returned review_url, then call create_1c_nomenclature with the returned request_id after approval."})
        return reply({"protocolVersion": version, "serverInfo": {"name": "rovik-onec-drafts", "version": "2.0"},
                      "capabilities": {"tools": {}},
                      "instructions": "Use the employee’s ticket, prepare the request and show the private review link. After private approval, call create_1c_document or create_1c_nomenclature with the same ticket. Only report confirmed results. Never post documents or automatically create missing items."})
    if method == "ping":
        return reply({})
    if method in {"resources/list", "resources/read"} and chat_identity.enabled():
        if method == "resources/list":
            return reply({"resources": [{"uri": WIDGET_URI, "name": "Service2 chat access",
                "mimeType": "text/html;profile=mcp-app"}]})
        if params.get("uri") not in {WIDGET_URI, PREVIOUS_WIDGET_URI, LEGACY_WIDGET_URI}:
            return error(-32602, "Unknown resource")
        return reply({"contents": [{"uri": params["uri"],
            "mimeType": "text/html+skybridge" if params["uri"] == LEGACY_WIDGET_URI else "text/html;profile=mcp-app",
            "text": render_to_string("onec_drafts/chat_identity_widget.html", {"confirmation_origin": confirmation_origin()}),
            "_meta": {"openai/widgetDescription": "Переход в Service2 для одного подтверждения сотрудника и возврата в этот чат. Не дублируйте переход ссылкой в тексте, если приложение отображается.",
                "openai/widgetPrefersBorder": False,
                "ui": {"prefersBorder": False, "csp": {"connectDomains": [], "resourceDomains": []}},
                "openai/widgetCSP": {"connect_domains": [], "resource_domains": [],
                    "redirect_domains": [confirmation_origin()]}}}]})
    if method == "tools/list":
        return reply({"tools": _connected_tools() if connected else _tools(request)})
    if method != "tools/call":
        return error(-32601, "Unknown method")
    args = params.get("arguments")
    tool = params.get("name")
    if not isinstance(args, dict):
        return error(-32602, "Invalid arguments")
    if connected:
        result = _connected_call(request, tool, args, authenticated, params.get("_meta"))
        response = reply(result)
        challenges = result.get("_meta", {}).get("mcp/www_authenticate", [])
        if len(challenges) == 1:
            # OAuth is only for connecting an account or replacing an invalid token.
            # Pending chat confirmation has no auth challenge and returns HTTP 200.
            response.status_code = 403 if authenticated else 401
            response["WWW-Authenticate"] = challenges[0]
        return response
    kind = next((key for key, name in CREATE_TOOLS.items() if name == tool), None)
    if kind:
        if set(args) != {"ticket"}:
            return error(-32602, "Only the approved personal ticket is accepted")
        try:
            outcome = writes.execute(args["ticket"], kind)
        except (drafts.DraftUnavailable, WriteError) as exc:
            return reply(_result(str(exc) or "Требуется действующий личный код и подтверждение его владельца.", error=True))
        failed = any(row["status"] == "unconfirmed" for row in outcome["results"])
        return reply(_result(json.dumps(outcome, ensure_ascii=False), error=failed))
    kind = next((key for key, name in KIND_TO_TOOL.items() if name == tool), None)
    if not kind:
        return error(-32602, "Unknown tool")
    try:
        row_id = drafts.submit(args.get("ticket"), kind, {k: v for k, v in args.items() if k != "ticket"})
    except drafts.DraftUnavailable:
        return reply(_result("Личный код недействителен для этого запроса.", error=True))
    except InvalidIntent as exc:
        return reply(_result(str(exc), error=True))
    url = _review_url(request, "onec_drafts_detail", pk=row_id)
    return reply(_result(f"Предложение готово. Открыть в личном Ровике: {url}. После личного подтверждения вызовите инструмент создания с этим же кодом."))


@login_required
@never_cache
@csrf_protect
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def drafts_home(request):
    try:
        rows = drafts.personal_requests(request.user.pk)
        row, ticket, message = None, None, ""
        if request.method == "POST" and not is_enabled(ONEC_DRAFTS):
            try:
                row, ticket = drafts.issue(request.user.pk, request.POST.get("kind"))
            except drafts.DraftLimit:
                message = "Достигнут часовой лимит запросов. Существующие предложения доступны ниже."
    except drafts.DraftUnavailable:
        raise Http404
    return render(request, "onec_drafts/home.html",
                  {"rows": rows[:30], "connected": is_enabled(ONEC_DRAFTS), "chat_identity": chat_identity.enabled(),
                   "ticket": ticket, "issued": row, "message": message})


@login_required
@never_cache
@csrf_protect
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def draft_detail(request, pk):
    try:
        rows = drafts.personal_requests(request.user.pk)
    except drafts.DraftUnavailable:
        raise Http404
    row = get_object_or_404(rows, pk=pk)
    connected = is_enabled(ONEC_DRAFTS)
    history_only = bool(row.chat_identity_id) or (row.token_hash is None and row.kind == "document") or (connected != (row.token_hash is None))
    message, renewed = "", ""
    choices = dict(row.selections)
    if request.method == "POST" and not history_only:
        choices = {key.removeprefix("line_"): value for key, value in request.POST.items()
                   if key.startswith("line_") and key[5:].isdigit() and value and len(value) == 36}
        try:
            if request.POST.get("action") == "renew":
                renewed = drafts.renew_approved(request.user.pk, pk)
                row.refresh_from_db()
                if connected:
                    message = "Срок подтверждения продлён. Вернитесь в чат."
            elif request.POST.get("action") != "preview":
                writes.approve(request.user.pk, pk, request.POST.get("digest"), request.POST.get("plan", ""), choices)
                row.refresh_from_db()
        except drafts.DraftUnavailable:
            raise Http404
        except WriteError as exc:
            message = str(exc)
    preview = {}
    if row.intent and not row.approved_at and not history_only:
        try:
            preview = writes.review_plan(row, choices)
        except WriteError as exc:
            message = message or str(exc)
    options = []
    from .services.onec_nomenclature_enrichment import photo_previews
    photos = photo_previews(row, preview.get("cards", []))
    for position, candidates in preview.get("candidates", {}).items():
        options.append({"position": position, "choices": [{"key": opt["Ref_Key"], "label": opt["Description"],
                        "article": opt["Артикул"], "selected": choices.get(position) == opt["Ref_Key"]} for opt in candidates]})
    return render(request, "onec_drafts/detail.html", {"row": row, "history_only": history_only, "connected": connected, "message": message or preview.get("message"), "renewed": renewed,
                  "digest": writes.review_digest(row), "plan": preview, "options": options,
                  "batch_items": (row.intent or {}).get("items", []), "photo_previews": photos,
                  "fields_json": json.dumps(row.intent.get("fields", {}), ensure_ascii=False, indent=2) if row.intent else "",
                  "tables_json": json.dumps(row.intent.get("tables", {}), ensure_ascii=False, indent=2) if row.intent else ""})
