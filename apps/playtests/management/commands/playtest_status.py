import json
import logging

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.utils.translation import gettext as _

from apps.playtests.operations import format_prometheus, health_check, snapshot

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = _("Read-only diagnostics for retention, quotas, and ingestion; JSON output without tester or run IDs.")

    def add_arguments(self, parser):
        parser.add_argument(
            "--check",
            action="store_true",
            help=_("Exit with an error if the purge is stale, failed, or has expired records pending."),
        )
        parser.add_argument(
            "--check-only",
            action="store_true",
            help="Run lightweight database connectivity and retention readiness checks without full table counts.",
        )
        parser.add_argument(
            "--format",
            choices=("json", "prometheus"),
            default="json",
            help=_("Output format: json (default) or prometheus."),
        )

    def handle(self, *args, **options):
        if options["check_only"]:
            try:
                status = health_check()
            except Exception as exc:
                logger.error("playtest_status_unavailable type=%s", type(exc).__name__)
                raise CommandError(_("playtest_status_unavailable; check the database and migrations.")) from None
            self.stdout.write(json.dumps(status, cls=DjangoJSONEncoder, sort_keys=True))
            if status["problems"]:
                raise CommandError(_("playtest_retention_not_ready; dry-run and execute the bounded purge."))
            return
        try:
            result = snapshot()
        except Exception as exc:
            logger.error("playtest_status_unavailable type=%s", type(exc).__name__)
            raise CommandError(_("playtest_status_unavailable; check the database and migrations.")) from None
        if options["format"] == "prometheus":
            self.stdout.write(format_prometheus(result), ending="")
        else:
            self.stdout.write(json.dumps(result, cls=DjangoJSONEncoder, sort_keys=True))
        retention = result["retention"]
        if options["check"] and retention["problems"]:
            raise CommandError(_("playtest_retention_not_ready; dry-run and execute the bounded purge."))
