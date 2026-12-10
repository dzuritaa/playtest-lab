import json
import uuid

from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import gettext as _

from apps.playtests.retention import reconcile


class Command(BaseCommand):
    help = _(
        "Reconcile retained quotas for a project; never deletes detail or refunds daily quota. Dry-run by default."
    )

    def add_arguments(self, parser):
        parser.add_argument("--project", required=True, help=_("Playtest Lab project UUID (not the registry project)."))
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true", help=_("Apply the reconciled budget values."))
        mode.add_argument("--dry-run", action="store_true", help=_("Simulate without writing (default)."))

    def handle(self, *args, **options):
        try:
            project_id = uuid.UUID(options["project"])
        except ValueError:
            raise CommandError(_("Invalid project; pass a Playtest Lab project UUID.")) from None
        try:
            result = reconcile(project_id, apply=options["apply"])
        except Exception:
            raise CommandError(
                _("playtest_reconciliation_unavailable; check the project, migrations, and database.")
            ) from None
        self.stdout.write(json.dumps(result, sort_keys=True))
