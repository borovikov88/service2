"""Host-side equivalent of the website consultant settings for first-party rollouts."""
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from pool_service.models import Organization
from pool_service.site_widget_packages import package, public_tag
from pool_service.site_widgets import DEFAULT_GREETING, WidgetForm, clean_origin, revision, save_widget, website_connections, widget_options


class Command(BaseCommand):
    help = "Configure one explicitly named website in its organization."

    def add_arguments(self, parser):
        parser.add_argument("--organization", type=int, required=True)
        parser.add_argument("--origin", required=True)
        parser.add_argument("--name", required=True)
        parser.add_argument("--title", required=True)
        parser.add_argument("--greeting", default=DEFAULT_GREETING)
        parser.add_argument("--max-url", default="")
        parser.add_argument("--existing-connection", type=UUID)
        parser.add_argument("--wordpress-zip", type=Path)
        parser.add_argument("--service-origin", required=True)

    @transaction.atomic
    def handle(self, *args, **options):
        org = Organization.objects.get(pk=options["organization"])
        qs = website_connections(org).select_for_update()
        origin = clean_origin(options["origin"])
        base = clean_origin(options["service_origin"])
        if options["existing_connection"]:
            connection = qs.filter(public_id=options["existing_connection"]).first()
            if not connection or not (connection.is_active and connection.channel.is_active):
                raise CommandError("The selected website connection is unavailable.")
        else:
            connection = qs.filter(settings__site_widget__origin=origin).first()
        data = {key: options[key] for key in ("name", "title", "greeting", "max_url")}
        data.update(origin=origin, enabled=True, revision=revision(connection) if connection else "")
        form = WidgetForm(data)
        if not form.is_valid():
            raise CommandError(str(form.errors.as_text()))
        if connection and widget_options(connection):
            current = widget_options(connection)
            if any(current.get(key) != form.cleaned_data[key] for key in ("origin", "title", "greeting", "max_url", "enabled")):
                raise CommandError("Existing widget settings differ. Use the organization settings to edit.")
        else:
            connection = save_widget(org, form, actor=None, connection_id=connection.pk if connection else None)
        if options["wordpress_zip"]:
            target = options["wordpress_zip"]
            with target.open("xb") as stream:
                stream.write(package("wordpress", public_tag(base, connection.public_id)).getvalue())
        self.stdout.write(f"Widget ready: {connection.public_id} {origin}")
