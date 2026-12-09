from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .customer_agreement_defaults import AgreementCustomerProfileForm, AgreementIssuerForm, AgreementSupplierProfileForm, AgreementVatPolicyForm
from .customer_agreement_profiles import AgreementCustomerProfile, AgreementIssuer, AgreementSupplierProfile
from .customer_agreement_views import _clients, _scope
from .models import Client, Organization


def _owner(request):
    access, _ = _scope(request)
    if access.role != "owner":
        raise PermissionDenied
    return access


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def customer_profile(request, client_id):
    access = _owner(request)
    with transaction.atomic():
        if request.method == "POST":
            Organization.objects.select_for_update().get(pk=access.organization_id)
            access = _owner(request)
        customer = get_object_or_404(_clients(access), pk=client_id)
        if request.method == "POST":
            Client.objects.select_for_update().get(pk=customer.pk, organization_id=access.organization_id)
        profile = getattr(customer, "agreement_profile", None) or AgreementCustomerProfile(counterparty=customer)
        form = AgreementCustomerProfileForm(request.POST if request.method == "POST" else None, instance=profile)
        if request.method == "POST" and form.is_valid():
            profile = form.save(commit=False)
            profile.updated_by = request.user
            profile.save()
            return redirect(reverse("customer_agreement_customer_profile", args=[customer.pk]) + f"?org_id={access.organization_id}")
    return render(request, "pool_service/customer_agreements/profile.html", {
        "title": f"Реквизиты для договоров: {customer.name}", "form": form,
        "return_url": reverse("client_detail", args=[customer.pk]),
    })


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def supplier_profile(request):
    access = _owner(request)
    selection = request.GET.getlist("issuer")
    if len(selection) > 1:
        return HttpResponseBadRequest("Выберите одного исполнителя.")
    selected = selection[0] if selection else ""
    if selected and selected != "new" and not (selected.isascii() and selected.isdecimal() and len(selected) <= 18):
        return HttpResponseBadRequest("Некорректный исполнитель.")
    is_new = selected == "new"
    forms_post = request.method == "POST"
    action = request.POST.get("action")
    with transaction.atomic():
        if forms_post:
            Organization.objects.select_for_update().get(pk=access.organization_id)
            access = _owner(request)
        organization = access.organization
        issuers = organization.agreement_issuers.all()
        profile_url = reverse("customer_agreement_supplier_profile") + f"?org_id={organization.pk}"
        issuer = get_object_or_404(issuers, pk=int(selected)) if selected and not is_new else None
        current_url = profile_url + (f"&issuer={selected}" if selected else "")
        if selected:
            form = AgreementIssuerForm(request.POST if forms_post and action == "profile" else None,
                                       instance=issuer, organization=organization)
        else:
            profile = getattr(organization, "agreement_profile", None) or AgreementSupplierProfile(organization=organization)
            form = AgreementSupplierProfileForm(request.POST if forms_post and action == "profile" else None, instance=profile)
        policies = organization.agreement_vat_policies.filter(issuer=issuer)
        taxes = None if is_new else AgreementVatPolicyForm(request.POST if forms_post and action == "vat" else None)
        if forms_post:
            if action == "profile" and form.is_valid():
                profile = form.save(commit=False)
                profile.organization = organization
                profile.updated_by = request.user
                profile.save()
                return redirect(profile_url + (f"&issuer={profile.pk}" if selected else ""))
            if action == "vat" and taxes is not None and taxes.is_valid():
                policy = taxes.save(commit=False)
                if policies.filter(valid_from__lte=policy.valid_until, valid_until__gte=policy.valid_from).exists():
                    taxes.add_error(None, "У исполнителя уже есть подтверждённая настройка на пересекающиеся даты.")
                else:
                    policy.organization = organization
                    policy.issuer = issuer
                    policy.created_by = request.user
                    policy.save()
                    return redirect(current_url)
            if action not in {"profile", "vat"} or (action == "vat" and is_new):
                return HttpResponseBadRequest("Неизвестное действие.")
    title = "Добавить исполнителя" if is_new else f"Реквизиты для договоров: {issuer.name if issuer else organization.name}"
    return render(request, "pool_service/customer_agreements/profile.html", {
        "title": title, "form": form, "taxes": taxes,
        "policies": [] if is_new else policies[:30], "issuers": issuers,
        "profile_url": profile_url, "primary_name": organization.name, "selected_issuer": selected,
        "return_url": reverse("customer_agreements") + f"?org_id={organization.pk}",
    })
