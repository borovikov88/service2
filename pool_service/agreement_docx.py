"""Private, data-only Word templates. Only supported WordprocessingML is copied to a fresh package."""
from bisect import bisect_right
from io import BytesIO
import re
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

from django.core.exceptions import ValidationError
from docx import Document
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from lxml import etree

from .customer_agreement_models import AgreementPurpose

FIELDS = {
    "customer": "Заказчик", "supplier": "Исполнитель", "supplier_intro": "Исполнитель и подписант в преамбуле",
    "customer_signatory": "Подписант и основание полномочий заказчика", "city": "Город",
    "supplier_details": "Реквизиты исполнителя", "customer_details": "Реквизиты заказчика",
    "supplier_signature": "Подписант исполнителя", "customer_signature": "Подписант заказчика",
    "payment": "Срок оплаты по подтверждённому профилю", "funding": "Источник средств после «за счёт»",
    "object_address": "Адрес бассейна", "procurement_basis": "Основание закупки",
    "months": "Выбранные месяцы с годом", "start": "Дата начала", "end": "Дата окончания",
    "monthly": "Цена месяца", "monthly_words": "Цена месяца прописью", "total": "Сумма договора",
    "total_words": "Сумма прописью", "vat": "НДС по договору", "subject": "Перечень товаров или услуг",
}
MARKER = re.compile(r"\{\{\s*([a-z_]+)\s*(?:\|([^{}\r\n]{1,300}))?\}\}")
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
SPACE = "{http://www.w3.org/XML/1998/namespace}space"
STRUCTURE = set("""document body p r t br cr tab tbl tr tc tblGrid gridCol sectPr
bookmarkStart bookmarkEnd proofErr lastRenderedPageBreak""".split())
PROPERTIES = set("""pPr rPr tblPr trPr tcPr pStyle rStyle tblStyle style styles docDefaults
pPrDefault rPrDefault latentStyles lsdException name aliases basedOn next link autoRedefine
qFormat uiPriority semiHidden unhideWhenUsed locked personal personalCompose personalReply
rsid outlineLvl jc spacing ind keepNext keepLines pageBreakBefore widowControl contextualSpacing
tabs suppressAutoHyphens numPr ilvl numId pBdr top left bottom right between bar bdr
shd textAlignment bidi mirrorIndents snapToGrid wordWrap suppressLineNumbers overflowPunct
rFonts b bCs i iCs caps smallCaps strike dstrike outline shadow emboss imprint noProof color sz szCs
u vertAlign kern w position highlight lang rtl cs vanish specVanish scale fitText
pgSz pgMar cols col docGrid pgNumType pgBorders titlePg type textDirection vAlign
tblW tblLook tblLayout tblInd tblBorders tblCellMar insideH insideV start end tblStylePr
tblStyleRowBandSize tblStyleColBandSize tblCellSpacing tblOverlap tblCaption tblDescription
tcW tcBorders tcMar gridSpan vMerge hMerge cantSplit tblHeader trHeight gridBefore gridAfter
cnfStyle hideMark noWrap tcFitText tblPrEx
numbering abstractNum nsid multiLevelType tmpl styleLink numStyleLink lvl startOverride
numFmt lvlText lvlJc suff lvlRestart isLgl legacy num abstractNumId lvlOverride
adjustRightInd autoSpaceDE autoSpaceDN framePr kinsoku suppressOverlap textScale""".split())
ALLOWED = STRUCTURE | PROPERTIES
BASIC_PARTS = ("word/document.xml", "word/styles.xml", "word/numbering.xml")
MAX_UPLOAD = 2 * 1024 * 1024
MAX_DOCUMENT_TEXT = 100000
MAX_BATCH_TEXT = 400000


def _safe_part(raw, main):
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True, remove_comments=True,
                             remove_pis=True, huge_tree=False)
    root = etree.fromstring(raw, parser)
    if root.getroottree().docinfo.doctype:
        raise ValidationError("DOCX должен содержать обычный текст и таблицы Word.")
    for node in list(root.iter()):
        tag = etree.QName(node)
        if tag.namespace != W or tag.localname not in ALLOWED:
            if main:
                raise ValidationError("Шаблон поддерживает текст и таблицы Word. Уберите рисунки, поля, колонтитулы и исправления.")
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
            continue
        for attr in list(node.attrib):
            if etree.QName(attr).namespace != W and attr != SPACE:
                del node.attrib[attr]
    if main:
        # Keep HTML preview and Word export bounded and consistent.
        if len(root.findall(".//" + qn("w:p"))) > 600 or len("".join(root.itertext())) > 80000:
            raise ValidationError("Сократите шаблон до 600 абзацев и 80 000 знаков.")
        for span in root.iter(qn("w:gridSpan")):
            width = span.get(qn("w:val"), "")
            if not width.isascii() or not width.isdigit() or len(width) > 2 or not 1 <= int(width) <= 64:
                raise ValidationError("Таблица поддерживает до 64 столбцов.")
        if len(list(root.iter(qn("w:tc")))) > 1200:
            raise ValidationError("Сократите таблицы шаблона до 1200 ячеек.")
        if root.findall(".//" + qn("w:tbl") + "//" + qn("w:tbl")):
            raise ValidationError("Используйте таблицы без вложенных таблиц.")
    etree.cleanup_namespaces(root)
    return etree.tostring(root, encoding="utf-8", xml_declaration=True, standalone=True)


def normalize(upload, purpose):
    if upload.size > MAX_UPLOAD or not upload.name.lower().endswith(".docx"):
        raise ValidationError("Выберите файл DOCX размером до 2 МБ.")
    try:
        with ZipFile(upload) as source:
            items = source.infolist()
            if len(items) > 160 or sum(i.file_size for i in items) > 12 * MAX_UPLOAD:
                raise ValidationError("Слишком большой распакованный DOCX.")
            if len({i.filename for i in items}) != len(items):
                raise ValidationError("Некорректная структура DOCX.")
            if any(re.match(r"word/(?:header|footer|footnotes|endnotes|comments\d*\.xml|vbaProject|embeddings/)", i.filename)
                   for i in items):
                raise ValidationError("Перенесите содержимое колонтитулов и примечаний в основной текст и удалите вложения.")
            if any(i.file_size > MAX_UPLOAD for i in items if i.filename in BASIC_PARTS):
                raise ValidationError("Слишком большой раздел документа Word.")
            parts = {p: _safe_part(source.read(p), p == BASIC_PARTS[0]) for p in BASIC_PARTS if p in source.namelist()}
        if BASIC_PARTS[0] not in parts:
            raise ValidationError("В DOCX отсутствует основной текст.")
        blank = BytesIO()
        Document().save(blank)
        clean = BytesIO()
        with ZipFile(blank) as base, ZipFile(clean, "w", ZIP_DEFLATED) as out:
            for info in base.infolist():
                out.writestr(info.filename, parts[info.filename] if info.filename in parts else base.read(info))
        document = Document(clean)
        fields = set()
        marker_count = 0
        for paragraph in document.element.body.iter(qn("w:p")):
            text = "".join(n.text or "" for n in paragraph.iter(qn("w:t")))
            for match in MARKER.finditer(text):
                marker_count += 1
                if marker_count > 250:
                    raise ValidationError("Допустимо до 250 подстановок на документ.")
                fields.add(match.group(1))
                if match.group(2) and match.group(1) not in {"payment", "funding"}:
                    raise ValidationError("Текст по умолчанию поддерживается в полях payment и funding.")
            rest = MARKER.sub("", text)
            if "{{" in rest or "}}" in rest:
                raise ValidationError("Проверьте написание подстановок в двойных фигурных скобках.")
        unknown = fields - FIELDS.keys()
        if unknown:
            raise ValidationError("Неизвестные поля: " + ", ".join(sorted(unknown)))
        required = {"customer", "months", "total"} if purpose == AgreementPurpose.MAINTENANCE else {"customer", "subject", "total"}
        if required - fields:
            raise ValidationError("Добавьте поля: " + ", ".join("{{" + k + "}}" for k in sorted(required-fields)))
        preview_blocks(document)
        return clean.getvalue()
    except (BadZipFile, KeyError, ValueError, TypeError, RuntimeError, OSError, AttributeError, IndexError, OverflowError, etree.XMLSyntaxError) as exc:
        raise ValidationError("Не удалось прочитать файл DOCX.") from exc


def _value(match, values):
    key, fallback = match.groups()
    if not values[key] and key in {"payment", "funding"}:
        return fallback or f"[{FIELDS[key]}]"
    return values[key]


def _fill(paragraph, values):
    nodes = [n for n in paragraph.iter(qn("w:t")) if n.text]
    text = "".join(n.text for n in nodes)
    ends, pos = [], 0
    for node in nodes:
        pos += len(node.text)
        ends.append(pos)
    for match in reversed(list(MARKER.finditer(text))):
        first = bisect_right(ends, match.start())
        last = bisect_right(ends, match.end() - 1)
        lo = match.start() - (ends[first - 1] if first else 0)
        hi = match.end() - (ends[last - 1] if last else 0)
        suffix = nodes[last].text[hi:]
        nodes[first].text = nodes[first].text[:lo] + _value(match, values)
        nodes[first].set(SPACE, "preserve")
        for idx in range(first + 1, last + 1):
            nodes[idx].text = ""
        nodes[last].text += suffix
        nodes[last].set(SPACE, "preserve")
    for node in nodes:
        if "\n" in (node.text or ""):
            node.text, *lines = node.text.split("\n")
            for line in lines:
                br = etree.Element(qn("w:br"))
                node.addnext(br)
                node = etree.Element(qn("w:t"))
                node.set(SPACE, "preserve")
                node.text = line
                br.addnext(node)


def filled_document(revision, values, *, budget=MAX_DOCUMENT_TEXT):
    document = Document(BytesIO(bytes(revision.document)))
    paragraphs = list(document.element.body.iter(qn("w:p")))
    remaining = min(MAX_DOCUMENT_TEXT, budget)
    for paragraph in paragraphs:
        text = "".join(n.text or "" for n in paragraph.iter(qn("w:t")))
        remaining -= len(text) + sum(len(_value(m, values)) - len(m.group(0)) for m in MARKER.finditer(text))
        if remaining < 0:
            raise ValidationError("Слишком большой результат подстановок. Сократите текст или число месяцев в партии.")
    for paragraph in paragraphs:
        _fill(paragraph, values)
    return document


def preview_blocks(document):
    blocks = []
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            rows = [[{"text": _Cell(tc, item).text, "span": tc.grid_span} for tc in row._tr.tc_lst] for row in item.rows]
            blocks.append({"rows": rows})
        elif item.text.strip():
            blocks.append({"text": item.text})
    return blocks
