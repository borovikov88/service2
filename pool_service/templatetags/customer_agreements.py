from django import template
from django.urls import reverse

from pool_service.customer_agreement_views import allowed_organizations

register = template.Library()


@register.simple_tag(takes_context=True)
def customer_contract_profile_link(context, customer):
    request = context.get("request")
    if not request or not request.user.is_authenticated or not customer.organization_id:
        return ""
    access = allowed_organizations(request.user).get(customer.organization_id)
    if access is None or access.role != "owner":
        return ""
    return reverse("customer_agreement_customer_profile", args=[customer.pk]) + f"?org_id={customer.organization_id}"
