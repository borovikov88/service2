from urllib.parse import urlencode
from decimal import Decimal
from io import BytesIO
from uuid import uuid4

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import FileResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from .agreement_catalog import available_templates, defaults_for
from .agreement_docx import filled_document, preview_blocks
from .agreement_template_documents import build_private_documents
from .client_queries import active_clients
from .customer_agreement_forms import MaintenanceDraftForm, TEMPLATE, build_documents
from .customer_agreement_defaults import service_addresses
from .customer_agreement_models import AgreementPurpose, AgreementTemplateRevision, CustomerAgreementDraft
from .customer_agreement_profiles import AgreementIssuer
from .models import Client, Employee, Organization, OrganizationAccess
from .services.crm_role_runtime import resolve_crm_capabilities
from .staff_call_models import StaffAccount

SALT = "service2.customer-agreement.preview.v1"
ROLES = ("owner", "manager")


def _organizations(actor):
    if not actor.is_authenticated or not actor.is_active:
        return []
    excluded = Employee.objects.filter(user=actor).filter(
        Q(is_active=False) | Q(employment_status="dismissed")
    ).values("organization_id")
    nonhuman = StaffAccount.objects.filter(user=actor).exclude(kind="person").values("organization_id")
    return list(OrganizationAccess.objects.filter(user=actor, role__in=ROLES)
                .exclude(organization_id__in=excluded).exclude(organization_id__in=nonhuman)
                .select_related("organization").order_by("organization_id", "pk"))


def _allowed(actor, access):
    grant = resolve_crm_capabilities(actor.pk, access.organization_id)
    if grant.managed and not grant.valid:
        return False
    return access.role == "owner" or (
        access.organization.crm_v2_write and bool(grant) and grant.edit_own_deals
    )


def allowed_organizations(actor):
    result = {}
    for access in _organizations(actor):
        if _allowed(actor, access) and (
            access.organization_id not in result or access.role == "owner"
        ):
            result[access.organization_id] = access
    return result


def _scope(request):
    options = allowed_organizations(request.user)
    selection = request.GET.getlist("org_id")
    if len(selection) > 1 or not options:
        raise PermissionDenied
    selected = selection[0] if selection else str(next(iter(options)))
    access = next((a for pk, a in options.items() if str(pk) == selected), None)
    if access is None:
        raise PermissionDenied
    return access, options


def _clients(access):
    qs = active_clients(Client.objects.filter(organization_id=access.organization_id))
    if access.role != "owner":
        qs = qs.filter(Q(crm_profile__responsible_id=access.user_id) | Q(crm_profile__manager_id=access.user_id))
    return qs.select_related("crm_profile", "agreement_profile")


def _drafts(access):
    qs = CustomerAgreementDraft.objects.filter(
        organization_id=access.organization_id,
        counterparty__organization_id=access.organization_id,
    ).select_related("counterparty")
    if access.role != "owner":
        qs = qs.filter(created_by_id=access.user_id, counterparty_id__in=_clients(access).values("id"))
    return qs


def _preview_token(request, access, client, documents, issuer):
    return signing.dumps({
        "user": request.user.pk, "org": access.organization_id, "client": client.pk,
        "batch": str(uuid4()), "template": documents[0]["template"],
        "documents": [{k: v for k, v in doc.items() if k != "blocks"} for doc in documents],
        "issuer": issuer.pk if issuer else None,
    }, salt=SALT, compress=True)


def _read_preview(request, access):
    raw = request.POST.get("preview_token", "")
    if not raw or len(raw) > 40000:
        raise signing.BadSignature
    token = signing.loads(raw, salt=SALT, max_age=1800)
    if token["user"] != request.user.pk or token["org"] != access.organization_id:
        raise PermissionDenied
    get_object_or_404(_clients(access), pk=token["client"])
    if token["template"] != TEMPLATE:
        first = token["documents"][0]
        revision = AgreementTemplateRevision.objects.filter(pk=first.get("revision_id"),
            template__organization_id=access.organization_id).first()
        if not revision or token["template"] != f"word-{revision.pk}":
            raise signing.BadSignature
        for doc in token["documents"]:
            if doc.get("revision_id") != revision.pk or doc["template"] != token["template"]:
                raise signing.BadSignature
            doc["blocks"] = preview_blocks(filled_document(revision, doc["values"]))
    if token.get("issuer") and not _active_issuers(access).filter(pk=token["issuer"]).exists():
        raise signing.BadSignature
    return token


def _save(request, access, token):
    # A replay returns the original batch; a preview itself never writes.
    lookup = dict(batch=token["batch"], organization_id=access.organization_id,
                  created_by_id=request.user.pk, counterparty_id=token["client"])
    try:
        with transaction.atomic():
            # Match the organization-first CRM lock order for membership changes.
            Organization.objects.select_for_update().get(pk=access.organization_id)
            current_actor = get_user_model().objects.select_for_update().get(pk=request.user.pk)
            current_access = allowed_organizations(current_actor).get(access.organization_id)
            if current_access is None:
                raise PermissionDenied
            locked_client = Client.objects.select_for_update().filter(
                pk=token["client"], organization_id=access.organization_id
            ).first()
            if locked_client is None or not _clients(current_access).filter(pk=locked_client.pk).exists():
                raise PermissionDenied
            access = current_access
            existing = _drafts(access).filter(**lookup).order_by("part").first()
            if existing:
                return existing
            if token.get("issuer") and not _active_issuers(access).filter(pk=token["issuer"]).exists():
                raise PermissionDenied
            CustomerAgreementDraft.objects.bulk_create([
                CustomerAgreementDraft(**lookup, part=doc["part"], template_version=doc["template"],
                                       template_revision_id=doc.get("revision_id"), snapshot=doc)
                for doc in token["documents"]
            ])
    except IntegrityError:
        # Handles only an already completed submission; unrelated DB errors propagate.
        if not _drafts(access).filter(**lookup).exists():
            raise
    return _drafts(access).filter(**lookup).order_by("part").first()


class RegistryFilters(forms.Form):
    q = forms.CharField(label="Заказчик или номер черновика", required=False, max_length=100,
                        widget=forms.TextInput(attrs={"type": "search", "class": "form-control"}))
    year = forms.IntegerField(label="Год обслуживания", required=False, min_value=2000, max_value=2099,
                              widget=forms.NumberInput(attrs={"class": "form-control"}))
    created_from = forms.DateField(label="Создан с", required=False, input_formats=["%Y-%m-%d"],
                                   widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}))
    created_to = forms.DateField(label="Создан по", required=False, input_formats=["%Y-%m-%d"],
                                 widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}))

    def clean(self):
        data = super().clean()
        start, end = data.get("created_from"), data.get("created_to")
        if start and end and end < start:
            self.add_error("created_to", "Конец периода не может быть раньше начала.")
        return data


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def registry(request):
    access, options = _scope(request)
    if request.method == "POST":
        # Forms left open before the release can still preview, print and save.
        return _create(request, access)

    org = access.organization
    registry_url = reverse("customer_agreements")
    base = registry_url + f"?org_id={org.pk}"
    filters = RegistryFilters(request.GET)
    drafts = _drafts(access)
    filtered = {}
    if filters.is_valid():
        filtered = {k: v for k, v in filters.cleaned_data.items() if v}
        if query := filtered.get("q"):
            match = Q(counterparty__name__icontains=query) | Q(snapshot__customer__icontains=query)
            if query.isascii() and query.isdigit() and len(query) <= 18:
                match |= Q(pk=int(query))
            drafts = drafts.filter(match)
        if year := filtered.get("year"):
            drafts = drafts.filter(snapshot__year=year)
        if created_from := filtered.get("created_from"):
            drafts = drafts.filter(created_at__date__gte=created_from)
        if created_to := filtered.get("created_to"):
            drafts = drafts.filter(created_at__date__lte=created_to)
    else:
        drafts = drafts.none()
    selected = None
    if request.GET.get("selected") is not None:
        pk = request.GET["selected"]
        if not pk.isascii() or not pk.isdigit() or len(pk) > 18:
            return HttpResponseBadRequest("Некорректный номер черновика.")
        if not filters.errors:
            selected = get_object_or_404(drafts, pk=int(pk))
    page = Paginator(drafts, 30).get_page(request.GET.get("page"))
    return render(request, "pool_service/customer_agreements/registry.html", {
        "organization": org, "options": options.values(), "base": base,
        "list_url": registry_url + "?" + urlencode({"org_id": org.pk, **filtered}),
        "filters": filters, "has_filters": bool(filtered) or bool(filters.errors),
        "page": page, "selected": selected,
        "can_edit_contract_profiles": access.role == "owner",
    })


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def create(request):
    access, _ = _scope(request)
    return _create(request, access)


def _active_issuers(access):
    return AgreementIssuer.objects.filter(organization_id=access.organization_id, is_active=True)


def _create(request, access):
    org = access.organization
    base = reverse("customer_agreement_create") + f"?org_id={org.pk}"
    registry_url = reverse("customer_agreements") + f"?org_id={org.pk}"
    issuers = _active_issuers(access)
    primary = getattr(org, "agreement_profile", None)
    issuer_choices = [("", getattr(primary, "legal_name", "") or org.name), *issuers.values_list("pk", "name")]
    templates = list(available_templates(org.pk))
    initial = {"year": timezone.localdate().year + 1, "grouping": "periods", "template": "auto",
               "purpose": AgreementPurpose.MAINTENANCE}
    previews, token, counterparty, error, addresses = [], "", None, "", []
    if request.method == "GET" and request.GET.get("client_id"):
        key = request.GET["client_id"]
        if not key.isascii() or not key.isdigit() or len(key) > 18:
            return HttpResponseBadRequest("Некорректный контрагент.")
        counterparty = get_object_or_404(_clients(access), pk=int(key))
        initial["counterparty"] = counterparty.pk
        profile = getattr(counterparty, "agreement_profile", None)
        initial.update(procurement_basis=getattr(profile, "procurement_basis", ""), extra_details=getattr(profile, "extra_details", ""))
        if request.GET.get("purpose") in AgreementPurpose.values:
            initial["purpose"] = request.GET["purpose"]
        addresses = service_addresses(org, counterparty)
        if len(addresses) == 1:
            initial["object_address"] = addresses[0]
    form = MaintenanceDraftForm(initial=initial, issuer_choices=issuer_choices, templates=templates)
    form.fields["object_address"].widget.choices = [("", "Выберите адрес")] + [(a, a) for a in addresses]
    status = 200
    if request.method == "POST":
        if len(request.POST.urlencode()) > 100000:
            return HttpResponseBadRequest("Запрос слишком большой.")
        action = request.POST.get("action")
        if action in ("save", "print"):
            try:
                payload = _read_preview(request, access)
            except signing.BadSignature:
                error, status = "Предпросмотр устарел. Сформируйте его ещё раз.", 409
            else:
                if action == "print":
                    return render(request, "pool_service/customer_agreements/print.html", {"documents": payload["documents"]})
                first = _save(request, access, payload)
                return redirect(f"{registry_url}&selected={first.pk}#agreement-preview")
        elif action == "preview":
            if len(request.POST.getlist("issuer")) > 1:
                return HttpResponseBadRequest("Выберите одного исполнителя.")
            form = MaintenanceDraftForm(request.POST, issuer_choices=issuer_choices, templates=templates)
            valid = form.is_valid()
            if form.cleaned_data.get("counterparty"):
                counterparty = _clients(access).filter(pk=form.cleaned_data["counterparty"]).first()
                if not counterparty:
                    raise PermissionDenied
                addresses = service_addresses(org, counterparty)
                form.fields["object_address"].widget.choices = [("", "Выберите адрес")] + [(x, x) for x in addresses]
            if valid:
                data = form.cleaned_data
                purpose = data["purpose"]
                selected = data["template"]
                if selected == "auto":
                    default = defaults_for(counterparty).get(purpose)
                    selected = str(default[0].pk) if default else TEMPLATE if purpose == AgreementPurpose.MAINTENANCE else ""
                private = next((t for t in templates if str(t.pk) == selected and t.purpose == purpose), None)
                revision = private.revisions.select_related("template").first() if private else None
                legacy = selected == TEMPLATE and purpose == AgreementPurpose.MAINTENANCE
                if not legacy and not revision:
                    form.add_error("template", "Выберите загруженный шаблон этого назначения.")
                if legacy and data.get("first_date"):
                    form.add_error("first_date", "Точная дата начала доступна для шаблонов Word.")
                if purpose == AgreementPurpose.MAINTENANCE:
                    address = data["object_address"] or (addresses[0] if len(addresses) == 1 else "")
                    if address not in addresses:
                        form.add_error("object_address", "Выберите адрес объекта из карточки." if addresses
                                       else "В карточке контрагента не указан адрес бассейна.")
                    else:
                        data["object_address"] = address
                else:
                    data["object_address"] = ""
                if not form.errors:
                    issuer = get_object_or_404(issuers, pk=data["issuer"]) if data["issuer"] else None
                    if revision:
                        try:
                            previews = build_private_documents(data, org, counterparty, issuer, revision)
                        except ValidationError as exc:
                            form.add_error(None, exc)
                        except ValueError:
                            form.add_error(None, "Проверьте текст полей: Word не поддерживает один из введённых символов.")
                    else:
                        previews = build_documents(data, org, counterparty, issuer=issuer)
                    if previews:
                        token = _preview_token(request, access, counterparty, previews, issuer)
            if form.errors:
                status = 400
        else:
            return HttpResponseBadRequest("Неизвестное действие.")

    return render(request, "pool_service/customer_agreements/create.html", {
        "organization": org, "form": form, "base": base, "registry_url": registry_url,
        "template_purposes": {str(t.pk): t.purpose for t in templates} | {TEMPLATE: AgreementPurpose.MAINTENANCE},
        "customer_defaults": {k: str(v[0].pk) for k, v in defaults_for(counterparty).items()} if counterparty else {},
        "previews": previews, "preview_token": token, "counterparty": counterparty, "error": error,
        "can_edit_contract_profiles": access.role == "owner",
    }, status=status)


@login_required
@never_cache
@require_GET
def counterparties(request):
    access, _ = _scope(request)
    selected = request.GET.get("counterparty")
    if selected is not None:
        if not selected.isascii() or not selected.isdigit() or len(selected) > 18:
            return HttpResponseBadRequest("Некорректный контрагент.")
        client = get_object_or_404(_clients(access), pk=int(selected))
        profile = getattr(client, "agreement_profile", None)
        return JsonResponse({"addresses": service_addresses(access.organization, client),
                             "procurement_basis": getattr(profile, "procurement_basis", ""),
                             "extra_details": getattr(profile, "extra_details", ""),
                             "defaults": {k: str(v[0].pk) for k, v in defaults_for(client).items()}})
    q = request.GET.get("q", "").strip()[:100]
    if len(q) < 2:
        return JsonResponse({"items": []})
    results = _clients(access).filter(
        Q(name__icontains=q) | Q(inn__icontains=q) | Q(crm_profile__legal_name__icontains=q)
    ).order_by("name", "pk")[:20]
    return JsonResponse({"items": [{"id": c.pk, "name": c.name, "inn": c.inn or ""} for c in results]})


@login_required
@never_cache
@require_GET
def print_saved(request, draft_id):
    access, _ = _scope(request)
    draft = get_object_or_404(_drafts(access), pk=draft_id)
    return render(request, "pool_service/customer_agreements/print.html", {"documents": [draft.snapshot]})


@login_required
@never_cache
@require_GET
def download_word(request, draft_id):
    from docx import Document

    access, _ = _scope(request)
    draft = get_object_or_404(_drafts(access), pk=draft_id)
    doc = draft.snapshot
    if draft.template_revision_id:
        revision = get_object_or_404(AgreementTemplateRevision, pk=draft.template_revision_id,
                                     template__organization_id=access.organization_id)
        result = filled_document(revision, doc["values"])
        note = result.add_paragraph("Черновик • Не подписан")
        result.element.body.insert(0, note._p)
        return _word_response(result, draft)
    result = Document()
    result.add_heading(doc["title"], 0)
    result.add_paragraph("Черновик • Не подписан")
    if doc.get("draft_notice"):
        result.add_paragraph(doc["draft_notice"])
    if doc.get("paragraphs"):
        for paragraph in doc["paragraphs"]:
            if paragraph["heading"]:
                result.add_heading(paragraph["text"], level=1)
            else:
                result.add_paragraph(paragraph["text"])
            if paragraph["text"] == "Обслуживание только в перечисленные месяцы.":
                _word_periods(result, doc)
    else:
        for title, value in (
            ("Исполнитель", doc["supplier"]), ("ИНН исполнителя", doc["supplier_inn"]),
            ("Заказчик", doc["customer"]), ("ИНН / КПП заказчика", " / ".join(filter(None, [doc["customer_inn"], doc["customer_kpp"]]))),
            ("Объект", doc["object_address"]), ("Предмет", doc["subject"]),
            ("Обязательства", doc.get("obligation", "")), ("Перечень работ", doc.get("scope", "")), ("Периодичность", doc.get("cadence", "")),
            ("Обязанности заказчика", doc.get("customer_duties", "")),
            *((("Основание закупки", doc["procurement_basis"]),) if doc.get("procurement_basis") else ()),
            ("Период", doc["start"] + " — " + doc["end"]),
            ("Приёмка", doc["acceptance"]), ("Оплата", doc["payment"]), ("НДС", doc["vat"]),
            ("Подписант исполнителя", doc["supplier_signatory"]), ("Подписант заказчика", doc["customer_signatory"]),
        ):
            result.add_paragraph(f"{title}: {value or 'Не заполнено'}")
        result.add_heading("График обслуживания", level=1)
        result.add_paragraph("Обслуживание только в перечисленные месяцы.")
        _word_periods(result, doc)
    return _word_response(result, draft)


def _word_response(result, draft):
    buffer = BytesIO()
    result.save(buffer)
    buffer.seek(0)
    response = FileResponse(buffer, as_attachment=True, filename=f"agreement-draft-{draft.pk}.docx")
    return response


def _word_periods(result, doc):
    periods = result.add_table(rows=1, cols=2)
    periods.style = "Table Grid"
    periods.rows[0].cells[0].text = "Месяц"
    periods.rows[0].cells[1].text = "Стоимость, ₽"
    for month in doc["months"]:
        row = periods.add_row()
        row.cells[0].text = month
        row.cells[1].text = f"{Decimal(doc['monthly']):.2f}"
    result.add_paragraph(f"Сумма, ₽: {doc['total']}")
