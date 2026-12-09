from io import BytesIO

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from .agreement_catalog import available_templates, default_rows
from .agreement_docx import FIELDS, normalize
from .customer_agreement_models import (
    AgreementPurpose, AgreementTemplate, AgreementTemplateRevision, ClientAgreementDefault, MadouAgreementDefault,
)
from .customer_agreement_profile_views import _owner
from .customer_agreement_views import _clients
from .models import Organization


def _locked_owner(request, org_id):
    Organization.objects.select_for_update().get(pk=org_id)
    access = _owner(request)
    if access.organization_id != org_id:
        raise PermissionDenied
    return access


class TemplateUpload(forms.Form):
    name = forms.CharField(label="Название", max_length=140)
    purpose = forms.ChoiceField(label="Назначение", choices=AgreementPurpose.choices)
    document = forms.FileField(label="Файл Word", widget=forms.ClearableFileInput(attrs={"accept": ".docx"}))
    for_madou = forms.BooleanField(label="Использовать по умолчанию для всех МАДОУ", required=False)
    previous = forms.IntegerField(widget=forms.HiddenInput, required=False, min_value=0)

    def clean(self):
        data = super().clean()
        if data.get("document") and data.get("purpose"):
            try:
                data["content"] = normalize(data["document"], data["purpose"])
            except ValidationError as exc:
                self.add_error("document", exc)
        return data


class DefaultChoices(forms.Form):
    def __init__(self, *args, organization_id, common=False, **kwargs):
        super().__init__(*args, **kwargs)
        for purpose, label in AgreementPurpose.choices:
            self.fields[purpose] = forms.ModelChoiceField(
                label=label, required=False, empty_label="Не задан" if common else "Наследовать общий выбор",
                queryset=available_templates(organization_id).filter(purpose=purpose),
            )


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def catalog(request, template_id=None):
    access = _owner(request)
    org_id = access.organization_id
    url = reverse("agreement_template_catalog") + f"?org_id={org_id}"
    templates = available_templates(org_id)
    item = get_object_or_404(templates, pk=template_id) if template_id else None
    revisions = item.revisions.defer("document") if item else None
    current = revisions.first() if item else None
    initial = {"previous": current.number if current else 0}
    if item:
        initial.update(name=item.name, purpose=item.purpose,
                       for_madou=MadouAgreementDefault.objects.filter(organization_id=org_id, template=item).exists())
    common = MadouAgreementDefault.objects.filter(organization_id=org_id)
    update_defaults = request.method == "POST" and request.POST.get("action") == "defaults"
    common_form = DefaultChoices(request.POST if update_defaults else None, organization_id=org_id, common=True,
                                 initial=dict(common.values_list("purpose", "template_id")))
    if update_defaults and common_form.is_valid():
        with transaction.atomic():
            _locked_owner(request, org_id)
            for purpose, choice in common_form.cleaned_data.items():
                if choice:
                    MadouAgreementDefault.objects.update_or_create(organization_id=org_id, purpose=purpose, defaults={"template": choice})
                else:
                    common.filter(purpose=purpose).delete()
        return redirect(url)
    form = TemplateUpload(request.POST if request.method == "POST" and not update_defaults else None,
                          request.FILES if request.method == "POST" else None, initial=initial)
    if item:
        form.fields["purpose"].disabled = True
        form.fields["name"].disabled = True
    if request.method == "POST" and not update_defaults and form.is_valid():
        data = form.cleaned_data
        with transaction.atomic():
            _locked_owner(request, org_id)
            if item and (data["previous"] != item.revisions.latest("number").number):
                form.add_error(None, "Появилась новая версия. Обновите страницу.")
            elif not item and templates.filter(name=data["name"], purpose=data["purpose"]).exists():
                form.add_error("name", "Такой шаблон уже существует. Откройте его, чтобы добавить версию.")
            else:
                if not item:
                    item = AgreementTemplate.objects.create(organization_id=org_id, name=data["name"], purpose=data["purpose"])
                AgreementTemplateRevision.objects.create(template=item, number=(current.number + 1 if current else 1),
                                                         document=data["content"], created_by=request.user)
                if data["for_madou"]:
                    MadouAgreementDefault.objects.update_or_create(organization_id=org_id, purpose=item.purpose,
                                                                  defaults={"template": item})
                else:
                    MadouAgreementDefault.objects.filter(organization_id=org_id, template=item).delete()
                return redirect(url)
    return render(request, "pool_service/customer_agreements/templates.html", {
        "form": form, "templates": templates.annotate(version=Max("revisions__number")),
        "common_form": common_form,
        "fields": FIELDS, "item": item, "revisions": revisions, "organization": access.organization, "base": url,
    })


@login_required
@never_cache
@require_GET
def source(request, revision_id):
    access = _owner(request)
    rev = get_object_or_404(AgreementTemplateRevision.objects.select_related("template"),
                            template__organization_id=access.organization_id, pk=revision_id)
    return FileResponse(BytesIO(bytes(rev.document)), as_attachment=True, filename=f"{rev.template.name}-v{rev.number}.docx")


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def client_defaults(request, client_id):
    access = _owner(request)
    org_id = access.organization_id
    with transaction.atomic():
        if request.method == "POST":
            access = _locked_owner(request, org_id)
        client = get_object_or_404(_clients(access), pk=client_id)
        existing = dict(ClientAgreementDefault.objects.filter(client=client).values_list("purpose", "template_id"))
        form = DefaultChoices(request.POST if request.method == "POST" else None, initial=existing,
                              organization_id=org_id)
        if request.method == "POST" and form.is_valid():
            for purpose, chosen in form.cleaned_data.items():
                if chosen:
                    ClientAgreementDefault.objects.update_or_create(client=client, purpose=purpose, defaults={"template": chosen})
                else:
                    ClientAgreementDefault.objects.filter(client=client, purpose=purpose).delete()
            return redirect("client_detail", client_id=client.pk)
    return render(request, "pool_service/customer_agreements/client_defaults.html", {
        "form": form, "client": client, "rows": default_rows(client), "organization": access.organization,
    })
