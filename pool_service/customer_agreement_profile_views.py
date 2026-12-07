from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .customer_agreement_defaults import AgreementCustomerProfileForm, AgreementSupplierProfileForm, AgreementVatPolicyForm
from .customer_agreement_profiles import AgreementCustomerProfile, AgreementSupplierProfile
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
    with transaction.atomic():
        if request.method == "POST":
            Organization.objects.select_for_update().get(pk=access.organization_id)
            access = _owner(request)
        organization = access.organization
        profile = getattr(organization, "agreement_profile", None) or AgreementSupplierProfile(organization=organization)
        action = request.POST.get("action")
        forms_post = request.method == "POST"
        form = AgreementSupplierProfileForm(request.POST if forms_post and action == "profile" else None, instance=profile)
        taxes = AgreementVatPolicyForm(request.POST if forms_post and action == "vat" else None)
        current_url = reverse("customer_agreement_supplier_profile") + f"?org_id={organization.pk}"
        if forms_post:
            if action == "profile" and form.is_valid():
                profile = form.save(commit=False)
                profile.updated_by = request.user
                profile.save()
                return redirect(current_url)
            if action == "vat" and taxes.is_valid():
                policy = taxes.save(commit=False)
                if organization.agreement_vat_policies.filter(valid_from__lte=policy.valid_until, valid_until__gte=policy.valid_from).exists():
                    taxes.add_error(None, "У организации уже есть подтверждённая настройка на пересекающиеся даты.")
                else:
                    policy.organization = organization
                    policy.created_by = request.user
                    policy.save()
                    return redirect(current_url)
            if action not in {"profile", "vat"}:
                return HttpResponseBadRequest("Неизвестное действие.")
    return render(request, "pool_service/customer_agreements/profile.html", {
        "title": f"Реквизиты для договоров: {organization.name}", "form": form, "taxes": taxes,
        "policies": organization.agreement_vat_policies.all()[:30],
        "return_url": reverse("customer_agreements") + f"?org_id={organization.pk}",
    })
