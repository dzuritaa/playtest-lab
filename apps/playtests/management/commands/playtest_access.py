"""Local-operator provisioning. Secrets go once to a new mode-0600 file."""

from datetime import timedelta
import hashlib
import json
import os
import secrets

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.playtests.configuration import create_game
from apps.playtests.models import PlaytestAccessToken, PlaytestProject


class Command(BaseCommand):
    help = "Provision project-scoped API credentials locally, or revoke by token ID. Requires server operator access."

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest="action", required=True)
        create = sub.add_parser("create")
        target = create.add_mutually_exclusive_group(required=True)
        target.add_argument("--project")
        target.add_argument("--game")
        create.add_argument("--studio")
        create.add_argument("--label", required=True)
        create.add_argument("--scope", choices=["read", "configure", "read_configure"], required=True)
        create.add_argument("--days", type=int, default=30)
        create.add_argument("--output", required=True)
        revoke = sub.add_parser("revoke")
        revoke.add_argument("token_id")

    def handle(self, *args, **options):
        if options["action"] == "revoke":
            try:
                with transaction.atomic():
                    token = PlaytestAccessToken.objects.select_for_update().get(pk=options["token_id"])
                    if token.revoked_at is None:
                        token.revoked_at = timezone.now()
                        token.save(update_fields=["revoked_at"])
            except (PlaytestAccessToken.DoesNotExist, ValidationError, ValueError) as exc:
                raise CommandError("token_unavailable") from exc
            self.stdout.write(json.dumps({"ok": True, "revoked": str(token.pk)}))
            return
        if not 1 <= options["days"] <= 365 or (options.get("game") and not options.get("studio")):
            raise CommandError("Use --days 1..365; --game requires --studio.")
        # Reserve the output path before committing any credential or project.
        try:
            descriptor = os.open(options["output"], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except OSError as exc:
            raise CommandError("credential_output_unavailable: choose a new writable path") from exc
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream, transaction.atomic():
                project = (
                    PlaytestProject.objects.get(pk=options["project"])
                    if options.get("project")
                    else create_game(options["game"], studio_name=options["studio"])
                )
                secret = "ptl_" + secrets.token_urlsafe(32)
                token = PlaytestAccessToken(
                    project=project,
                    label=options["label"],
                    scope=options["scope"],
                    digest=hashlib.sha256(secret.encode()).hexdigest(),
                    expires_at=timezone.now() + timedelta(days=options["days"]),
                )
                token.full_clean()
                token.save()
                stream.write(secret + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        except Exception as exc:
            os.unlink(options["output"])
            raise CommandError("credential_creation_failed: check project, fields and storage") from exc
        self.stdout.write(
            json.dumps(
                {
                    "ok": True,
                    "project_id": str(project.pk),
                    "token_id": str(token.pk),
                    "expires_at": token.expires_at.isoformat(),
                }
            )
        )
