import re

from .customer_agreement_models import AgreementPurpose, AgreementTemplate, ClientAgreementDefault, MadouAgreementDefault


def available_templates(org_id):
    return AgreementTemplate.objects.filter(organization_id=org_id)


def is_madou(client):
    profile = getattr(client, "crm_profile", None)
    titles = (client.name, getattr(profile, "legal_name", ""), getattr(profile, "onec_name", ""))
    return any(re.search(r"\bмадоу\b|\bмуниципальное\W+автономное\W+дошкольное\W+образовательное\W+учреждение\b",
                         value or "", re.IGNORECASE) for value in titles)


def defaults_for(client):
    from django.db.models import F

    scope = dict(template__organization_id=client.organization_id, template__purpose=F("purpose"))
    values = {}
    if is_madou(client):
        common = MadouAgreementDefault.objects.filter(organization_id=client.organization_id, **scope)
        values.update({row.purpose: (row.template, "Для всех МАДОУ") for row in common.select_related("template")})
    own = ClientAgreementDefault.objects.filter(client=client, **scope)
    values.update({row.purpose: (row.template, "Для этого заказчика") for row in own.select_related("template")})
    return values


def default_rows(client):
    values = defaults_for(client)
    return [{"purpose": key, "label": label, "template": values.get(key, (None, ""))[0],
             "source": values.get(key, (None, ""))[1]} for key, label in AgreementPurpose.choices]
