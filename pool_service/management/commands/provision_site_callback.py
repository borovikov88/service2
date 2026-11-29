"""Provision one write-only website connection with a server-private handoff."""
import json
import os
from pathlib import Path
import secrets
import stat
from uuid import UUID, uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from pool_service.communication_models import ChannelConnection, CommunicationChannel
from pool_service.crm_commercial_models import CrmIntakeActivation
from pool_service.models import Organization


class Command(BaseCommand):
    help = "Provision the main website's callback connection. Use an owner-only directory outside the web root."

    def add_arguments(self, parser):
        parser.add_argument("--organization", required=True, type=int)
        parser.add_argument("--private-file", required=True, type=Path)

    @transaction.atomic
    def handle(self, *args, **options):
        path = options["private_file"].absolute()
        parent = path.parent
        if parent.resolve(strict=True) != parent or parent.stat().st_uid != os.geteuid() or parent.stat().st_mode & 0o077:
            raise CommandError("Use an owner-only directory.")
        org = Organization.objects.select_for_update().get(pk=options["organization"])
        if not (org.crm_v2_read and org.crm_v2_write and org.crm_intake_process
                and CrmIntakeActivation.objects.filter(organization=org).exists()):
            raise CommandError("CRM intake must be active.")
        channel, _ = CommunicationChannel.objects.get_or_create(organization=org,
            kind=CommunicationChannel.KIND_SITE_CALLBACK, name="Основной сайт")
        account = "aqualine22.ru"
        connection = ChannelConnection.objects.select_for_update().filter(channel=channel, external_id=account).first()
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            if connection:
                raise CommandError("The existing credential has no matching private handoff.")
            config = {"id": str(uuid4()), "token": secrets.token_urlsafe(48)}
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as stream:
                json.dump(config, stream)
                stream.flush()
                os.fsync(stream.fileno())
        else:
            with os.fdopen(fd) as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                    raise CommandError("Unsafe credential handoff permissions.")
                try:
                    config = json.loads(stream.read(1024))
                    UUID(config["id"])
                    if not isinstance(config["token"], str) or len(config["token"]) < 48:
                        raise ValueError
                except (KeyError, TypeError, ValueError):
                    raise CommandError("Invalid private handoff file.") from None
        if not channel.is_active:
            raise CommandError("The site channel is disabled.")
        if connection:
            if (str(connection.public_id) != config["id"] or not connection.is_active
                    or not connection.check_api_token(config["token"])):
                raise CommandError("Existing connection does not match. No credentials changed.")
        else:
            connection = ChannelConnection(channel=channel, external_id=account, name="Формы WordPress",
                                           public_id=config["id"])
            connection.set_api_token(config["token"])
            connection.save()
        self.stdout.write("Callback connection is ready.")
