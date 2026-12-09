from calendar import monthrange
from datetime import date

from .agreement_docx import MAX_BATCH_TEXT, filled_document, preview_blocks
from .customer_agreement_annual import _amount, _ruble_words
from .customer_agreement_defaults import payment_terms, vat_for_dates
from .customer_agreement_models import AgreementPurpose


def _details(name, address, inn, kpp, profile, *, ogrn="", extra="", entrepreneur=False):
    lines = [name]
    for label, value in (
        ("Адрес", address), ("ИНН", inn), ("КПП", kpp), ("ОГРНИП" if entrepreneur else "ОГРН", ogrn),
        ("Банк", getattr(profile, "bank_name", "")), ("БИК", getattr(profile, "bank_bik", "")),
        ("р/с", getattr(profile, "settlement_account", "")), ("к/с или ЕКС", getattr(profile, "correspondent_account", "")),
    ):
        if entrepreneur and label == "КПП":
            continue
        lines.append(f"{label}: {value}" if value else f"{label}: __________")
    if extra:
        lines.append(extra)
    return "\n".join(lines)


def _values(data, org, client, issuer):
    supplier = issuer or getattr(org, "agreement_profile", None)
    customer = getattr(client, "agreement_profile", None)
    crm = getattr(client, "crm_profile", None)
    supplier_name = getattr(supplier, "legal_name", "") or (issuer.name if issuer else org.name)
    customer_name = getattr(crm, "legal_name", "") or client.name
    sign = getattr(supplier, "signatory", "") or "[подписант исполнителя]"
    customer_sign = getattr(customer, "signatory", "") or "[подписант заказчика]"
    individual = issuer and issuer.is_entrepreneur
    intro = (f"{supplier_name}, именуемый в дальнейшем «Исполнитель»" if individual else
             f"{supplier_name}, именуемое в дальнейшем «Исполнитель», в лице {sign}")
    return {
        "customer": customer_name, "supplier": supplier_name, "supplier_intro": intro,
        "supplier_signature": sign, "customer_signatory": customer_sign, "customer_signature": customer_sign,
        "city": (issuer.city if issuer else org.city) or "__________", "object_address": data.get("object_address", ""),
        "procurement_basis": data.get("procurement_basis") or getattr(customer, "procurement_basis", "") or "[основание закупки заказчика]",
        "supplier_details": _details(supplier_name, getattr(supplier, "legal_address", "") or ("" if issuer else org.address),
                                     getattr(supplier, "inn", "") or ("" if issuer else org.inn),
                                     getattr(supplier, "kpp", ""), supplier, ogrn=getattr(supplier, "ogrn", ""), entrepreneur=individual),
        "customer_details": _details(customer_name, getattr(customer, "legal_address", ""), client.inn,
                                     getattr(crm, "kpp", ""), customer, ogrn=getattr(crm, "ogrn", ""),
                                     extra=data.get("extra_details") or getattr(customer, "extra_details", "")),
        "subject": data.get("description", ""),
        "payment": payment_terms(customer)[1].removeprefix("Срок оплаты: ").rstrip("."),
        "funding": getattr(customer, "payment_funding", ""),
    }


def build_private_documents(data, org, client, issuer, revision):
    from .customer_agreement_forms import MONTHS

    values = _values(data, org, client, issuer)
    periods = []
    if revision.template.purpose == AgreementPurpose.MAINTENANCE:
        year, monthly = data["year"], data["monthly"]
        names = dict(MONTHS)
        for group in data["groups"]:
            start = date(year, group[0], 1)
            if not periods and data.get("first_date"):
                start = data["first_date"]
            end = date(year, group[-1], monthrange(year, group[-1])[1])
            periods.append((start, end, [names[m].lower() for m in group], monthly * len(group)))
    else:
        monthly = None
        periods.append((data["from_date"], data["to_date"], [], data["price"]))
    policies = list(org.agreement_vat_policies.filter(issuer=issuer, valid_from__lte=periods[-1][1],
                                                      valid_until__gte=periods[0][0]))
    documents = []
    budget = MAX_BATCH_TEXT
    for part, (start, end, months, total) in enumerate(periods, 1):
        schedule = ""
        if months:
            schedule = " и ".join(filter(None, [", ".join(months[:-1]), months[-1]])) + f" {start.year} года"
        total_str = f"{total:.2f}"
        fields = dict(
            values, start=start.strftime("%d.%m.%Y"), end=end.strftime("%d.%m.%Y"), months=schedule,
            total=_amount(total_str), total_words=_ruble_words(total_str),
            monthly=_amount(f"{monthly:.2f}") if monthly else "", monthly_words=_ruble_words(f"{monthly:.2f}") if monthly else "",
            vat=vat_for_dates(policies, start, end, total) or "[НДС требует подтверждения]",
        )
        document = filled_document(revision, fields, budget=budget)
        budget -= sum(len(t.text or "") for t in document.element.body.xpath(".//w:t"))
        documents.append({
            "template": f"word-{revision.pk}", "revision_id": revision.pk, "values": fields, "part": part,
            "title": revision.template.name, "version": revision.number, "purpose": revision.template.purpose,
            "customer": fields["customer"], "year": start.year, "start": fields["start"], "end": fields["end"],
            "months": months, "total": total_str, "blocks": preview_blocks(document),
        })
    return documents
