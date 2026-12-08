"""Organization-scoped pool drawings. Opening a drawing or its takeoff never creates an estimate."""
import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, RequestDataTooBig
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods

from .client_queries import readable_clients
from .estimate_models import PoolDesignProject
from .services.pool_estimates import allowed_organizations

FORMATS = {f"aqualine.pool-pilot/{version}" for version in range(1, 7)}
MAX_PROJECT_BYTES = 2_000_000


def organization_for_request(request, *, allow_default=False):
    organizations = {str(org.pk): org for org in allowed_organizations(request.user)}
    ids = request.GET.getlist("organization")
    if len(ids) == 1 and ids[0] in organizations:
        return organizations[ids[0]]
    if not ids and allow_default and organizations:
        return organizations.get(str(request.session.get("estimate_organization"))) or next(iter(organizations.values()))
    raise PermissionDenied


@login_required
@never_cache
@require_GET
def designer_page(request):
    organization = organization_for_request(request, allow_default=True)
    return render(request, "pool_service/estimates/designer.html", {"organization": organization})


@login_required
@never_cache
@require_GET
def design_projects(request):
    organization = organization_for_request(request)
    projects = PoolDesignProject.objects.filter(organization=organization)
    rows = projects.order_by("-updated_at", "identifier").values("identifier", "title", "client", "revision", "updated_at")
    # Use the same contact visibility as the directory, and always narrow to this drawing's organization.
    names = readable_clients(request.user).filter(organization=organization).exclude(name="").order_by().values_list("name", flat=True).distinct()
    clients = set(names)
    items = []
    for row in rows:
        if row["client"]:
            clients.add(row["client"])
        items.append({"id": row["identifier"], "name": row["title"], "client": row["client"],
                      "revision": row["revision"], "updated": row["updated_at"]})
    return JsonResponse({"projects": items, "clients": sorted(clients, key=str.casefold)})


def read_document(request):
    if request.content_type != "application/json":
        raise ValueError
    if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_PROJECT_BYTES or len(request.body) > MAX_PROJECT_BYTES:
        raise RequestDataTooBig
    body = json.loads(request.body.decode("utf-8"))
    revision, document = body["revision"], body["document"]
    if type(revision) is not int or not 0 <= revision < 2**53-1 or document["format"] not in FORMATS:
        raise ValueError
    project = document["project"]
    title, client = project["name"], project.get("client", "")
    if not isinstance(title, str) or not title.strip() or len(title) > 100 or not isinstance(client, str) or len(client) > 255:
        raise ValueError
    # Ensure SQL JSON storage and replay comparison see the same finite, UTF-8 data.
    json.dumps(document, allow_nan=False, ensure_ascii=False).encode("utf-8")
    return revision, {"title": title.strip(), "client": client.strip(), "document": document}


@login_required
@never_cache
@csrf_protect
@require_http_methods(["GET", "PUT"])
def design_project(request, identifier):
    organization = organization_for_request(request)
    projects = PoolDesignProject.objects.filter(organization=organization, identifier=identifier)
    if request.method == "GET":
        record = projects.values("revision", "document").first()
        if record is None:
            return JsonResponse({"error": "Проект не найден."}, status=404)
        return JsonResponse({"id": identifier, **record})

    try:
        revision, fields = read_document(request)
    except RequestDataTooBig:
        return JsonResponse({"error": "Размер проекта превышает 2 МБ."}, status=413)
    except (ValueError, KeyError, TypeError, RecursionError):
        return JsonResponse({"error": "Проверьте название и формат проекта."}, status=400)

    if revision == 0:
        record, created = PoolDesignProject.objects.get_or_create(organization=organization, identifier=identifier, defaults=fields)
        if created:
            return JsonResponse({"id": identifier, "revision": 1}, status=201)
    else:
        if projects.filter(revision=revision).update(**fields, revision=revision+1, updated_at=timezone.now()):
            return JsonResponse({"id": identifier, "revision": revision+1})
        record = projects.first()
    if record and record.revision == revision+1 and json.dumps(record.document, sort_keys=True) == json.dumps(fields["document"], sort_keys=True):
        return JsonResponse({"id": identifier, "revision": record.revision})
    return JsonResponse({"error": "Проект уже изменён. Откройте свежую версию или сохраните свою копию."}, status=409)
