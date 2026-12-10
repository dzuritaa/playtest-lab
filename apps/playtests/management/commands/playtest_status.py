import json

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.utils.translation import gettext as _

from apps.playtests.operations import format_prometheus, snapshot


class Command(BaseCommand):
    help = _("Read-only diagnostics for retention, quotas, and ingestion; JSON output without tester or run IDs.")

    def add_arguments(self, parser):
        parser.add_argument(
            "--check",
            action="store_true",
            help=_("Exit with an error if the purge is stale, failed, or has expired records pending."),
        )
        parser.add_argument(
            "--format",
            choices=("json", "prometheus"),
            default="json",
            help="Output format: json (default) or prometheus.",
        )

    def handle(self, *args, **options):
        try:
            result = snapshot()
        except Exception:
            raise CommandError(_("playtest_status_unavailable; check the database and migrations.")) from None
        if options["format"] == "prometheus":
            self.stdout.write(format_prometheus(result), ending="")
        else:
            self.stdout.write(json.dumps(result, cls=DjangoJSONEncoder, sort_keys=True))
        retention = result["retention"]
        if options["check"] and (retention["problems"] or retention["last_failure_codes"]):
            raise CommandError(_("playtest_retention_not_ready; dry-run and execute the bounded purge."))
