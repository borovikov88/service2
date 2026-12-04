"""CMS installers contain the same public embed as the copy button."""
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404
from django.templatetags.static import static
from django.utils.html import format_html
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .communication_views import _context
from .site_widgets import website_connections, widget_options

TEMPLATES = Path(__file__).with_name("widget_installers")


def public_tag(base_url, public_id):
    return str(format_html('<script async data-rovik-widget="{}" src="{}?widget={}" data-noptimize="1" referrerpolicy="origin"></script>',
                           public_id, base_url.rstrip("/") + static("pool_service/site-widget/embed.js"), public_id))


def embed_tag(request, connection):
    return public_tag(request.build_absolute_uri("/"), connection.public_id)


def package(cms, tag):
    if cms not in ("wordpress", "opencart"):
        raise Http404
    source = TEMPLATES / cms
    contents = BytesIO()
    with ZipFile(contents, "w", ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*.php")):
            archive.writestr(str(path.relative_to(source)), path.read_text(encoding="utf-8").replace("__PUBLIC_EMBED__", tag))
    contents.seek(0)
    return contents


@login_required
@never_cache
@require_GET
def download(request, connection_id, cms):
    org = _context(request, "can_manage_channels")
    connection = get_object_or_404(website_connections(org), pk=connection_id)
    if not widget_options(connection):
        raise Http404
    name = "rovik-consultant.ocmod.zip" if cms == "opencart" else "rovik-consultant.zip"
    return FileResponse(package(cms, embed_tag(request, connection)), as_attachment=True, filename=name,
                        content_type="application/zip")
