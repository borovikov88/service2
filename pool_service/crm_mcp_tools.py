"""Adapter from the authenticated Service2 v2 grant to ordinary CRM commands."""
from urllib.parse import urlencode, urljoin

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.urls import reverse

from .client_queries import readable_clients
from .contact_creation import authorize_contact_creation, create_directory_customer_command
from .contact_directory import search_contacts
from .crm_commercial_models import CrmPipeline
from . import crm_lead_views
from .crm_live_views import _deal_queryset
from .crm_mcp_schema import TOOLS, validate_input
from .finance_mcp_auth import crm_consent_organizations, crm_grant_includes, lock_crm_authorization, resource_url
from .models import FinanceMcpPrincipalOrganization, Organization
from .services.crm_commercial_access import can_view_team_deals
from .services.crm_commercial_commands import CommercialConflict, PREPARATORY_STAGES, create_commercial_deal, execute_commercial_command
from .services.crm_lead_access import leads_for_user
from .services.crm_lead_commands import execute_lead_command
from .services.crm_permissions import crm_staff_users
from .services.crm_role_runtime import resolve_crm_capabilities
from .services.permissions import company_has_access
from .staff_call_models import StaffAccount


def _card_url(organization, kind, pk, *, pipeline_id=None):
    if kind in {"contact", "company"}:
        path = reverse("client_detail", args=[pk])
    else:
        name = "crm_live_leads" if kind == "lead" else "crm_live_workspace"
        params = {"org_id": organization.pk, kind: pk}
        if pipeline_id:
            params["pipeline"] = pipeline_id
        path = reverse(name) + "?" + urlencode(params)
    return urljoin(resource_url(), path)


def _search(actor, organization, kind, query):
    query = query.strip()
    if len(query) < 3:
        raise ValidationError("Введите не менее трёх символов для поиска.")
    if kind in {"contact", "company"}:
        client_type = "private" if kind == "contact" else "legal"
        clients = readable_clients(actor).filter(organization=organization, client_type=client_type)
        rows = search_contacts(clients, actor, query).order_by("name", "pk").values("id", "name")[:20]
    elif kind == "lead":
        leads = crm_lead_views._queryset(actor, organization).filter(
            Q(title__icontains=query) | Q(need__icontains=query) | Q(client__name__icontains=query)
        ).order_by("-received_at", "-pk")[:20]
        visible = crm_lead_views._serialize_many(leads, actor, crm_lead_views._capabilities(actor, organization))
        rows = [{key: row[key] for key in ("id", "title", "revision")} for row in visible]
    else:
        rows = _deal_queryset(actor, organization).filter(
            Q(title__icontains=query) | Q(work_subject__icontains=query) | Q(client__name__icontains=query)
        ).order_by("-pk").values("id", "title", "revision", "pipeline_id")[:20]
    return {"records": [{**row, "url": _card_url(organization, kind, row["id"], pipeline_id=row.get("pipeline_id"))}
                        for row in rows]}


def _scope(grant, organization_id, *, write):
    scopes = FinanceMcpPrincipalOrganization.objects.filter(principal_id=grant.principal_id)
    organizations = Organization.objects
    if write:
        scopes = scopes.select_for_update()
        organizations = organizations.select_for_update()
    if (not crm_grant_includes(grant, organization_id) or not grant.authorized_by_id
            or not scopes.filter(organization_id=organization_id).exists()):
        raise PermissionDenied
    organization = organizations.filter(pk=organization_id).first()
    actor = grant.authorized_by
    if not organization or not company_has_access(organization):
        raise PermissionDenied
    if not crm_staff_users(organization).filter(pk=actor.pk).exists():
        raise PermissionDenied
    return actor, organization


def _write(name, arguments, actor, organization):
    values = dict(arguments)
    common = {"actor": actor, "organization": organization, "operation_key": values.pop("operation_key")}
    values.pop("organization_id")
    if name == "create_crm_contact":
        result = create_directory_customer_command(**common, **values)
        return {**result, **{key.replace("_id", "_url"): _card_url(organization, key[:-3], value)
                            for key, value in result.items()}}
    if name == "create_crm_deal":
        kind = "deal"
        result = create_commercial_deal(**common, **values)
    elif name == "create_crm_lead":
        kind = "lead"
        result = execute_lead_command(**common, command_type="lead.create", changes=values)
    else:
        kind = values["kind"]
        command = execute_lead_command if kind == "lead" else execute_commercial_command
        result = command(**common, command_type=kind + ".comment", subject_id=values["record_id"],
                         expected_revision=values["expected_revision"], changes={"body": values["body"]})
    pk = result[kind + "_id"]
    cards = leads_for_user(actor, organization) if kind == "lead" else _deal_queryset(actor, organization)
    card = cards.filter(pk=pk).first()
    if not card:
        raise PermissionDenied
    return {**result, "url": _card_url(organization, kind, pk, pipeline_id=getattr(card, "pipeline_id", None))}


class CrmToolError(Exception):
    """A validation or access message safe to return to the requesting employee."""


def dispatch(authenticated, name, arguments):
    try:
        return _dispatch(authenticated, name, arguments)
    except CommercialConflict as exc:
        raise CrmToolError("Конфликт ключа операции или устаревшая версия карточки. Проверьте карточку.") from exc
    except PermissionDenied as exc:
        raise CrmToolError("Карточка или действие недоступны этому сотруднику в выбранной организации.") from exc
    except ValidationError as exc:
        raise CrmToolError(exc.messages[0]) from exc


def _dispatch(authenticated, name, arguments):
    definition = TOOLS[name]
    validate_input(arguments, definition["inputSchema"])
    if not definition["annotations"]["readOnlyHint"]:
        with transaction.atomic():
            grant = lock_crm_authorization(authenticated)
            actor, organization = _scope(grant, arguments["organization_id"], write=True)
            result = _write(name, arguments, actor, organization)
            # Domain commands lock linked tasks before the employee, like the calendar.
            # Recheck employment and directory access before the outer transaction commits.
            using = organization._state.db
            authorize_contact_creation(using, actor, organization)
            if StaffAccount.objects.using(using).select_for_update().filter(
                    organization=organization, user=actor, kind__in=("service", "system")).exists():
                raise PermissionDenied
            return result
    grant = authenticated.grant
    if name == "list_crm_organizations":
        return {"organizations": [{"id": item.organization_id, "name": item.organization.name}
                for item in crm_consent_organizations(grant.authorized_by, grant.client)
                if crm_grant_includes(grant, item.organization_id)]}
    actor, organization = _scope(grant, arguments["organization_id"], write=False)
    if name == "list_crm_pipelines":
        caps = resolve_crm_capabilities(actor.pk, organization.pk)
        if not (organization.crm_v2_write and can_view_team_deals(actor, organization)
                and caps.create_own_deals and caps.manage_own_next_action):
            raise PermissionDenied
        pipelines = CrmPipeline.objects.filter(organization=organization, is_active=True,
            code__in=PREPARATORY_STAGES).prefetch_related("stages")
        items = []
        for pipeline in pipelines:
            code = PREPARATORY_STAGES[pipeline.code][0]
            stage = next((stage for stage in pipeline.stages.all() if stage.is_active and stage.code == code), None)
            if stage:
                items.append({"id": pipeline.pk, "code": pipeline.code, "name": pipeline.name,
                              "initial_stage": {"id": stage.pk, "name": stage.name}})
        return {"pipelines": items}
    return _search(actor, organization, arguments["kind"], arguments["query"])
