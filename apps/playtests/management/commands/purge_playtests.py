import json
import logging

from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import gettext as _

from apps.playtests.retention import purge

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = _("Bounded purge of expired telemetry. Dry-run by default. Example: purge_playtests --apply --limit 25.")

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--apply", action="store_true", help=_("Delete expired data and update budget and heartbeat.")
        )
        mode.add_argument(
            "--dry-run",
            action="store_true",
            help=_("Simulate without deleting, cleaning up, or writing heartbeat (default)."),
        )
        parser.add_argument("--limit", type=int, default=25, help=_("Maximum runs per invocation (1-1000)."))
        parser.add_argument("--batch-size", type=int, default=1, help=_("Runs per transactional group (1-10)."))
        parser.add_argument(
            "--time-budget", type=float, default=15, help=_("Seconds before stopping new groups (up to 120).")
        )
        parser.add_argument("--format", choices=("json", "text"), default="json")

    def handle(self, *args, **options):
        try:
            result = purge(
                apply=options["apply"],
                limit=options["limit"],
                batch_size=options["batch_size"],
                time_budget=options["time_budget"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        except Exception as exc:
            logger.error("playtest_purge_unavailable type=%s", type(exc).__name__)
            raise CommandError(
                _("playtest_purge_unavailable; check the database and migrations, then run dry-run again.")
            ) from None
        if options["format"] == "json":
            self.stdout.write(json.dumps(result, sort_keys=True))
        else:
            self.stdout.write(
                f"mode={result['mode']} deleted={result['deleted_runs']} would_delete={result['would_delete_runs']} remaining={result['expired_remaining']} complete={result['complete']}"
            )
        if options["apply"] and not result["complete"]:
            if result.get("progressing"):
                raise CommandError(
                    "playtest_purge_progressing; backlog remains, repeat the bounded purge.",
                    returncode=3,
                )
            raise CommandError(
                _("playtest_purge_incomplete; check playtest_status and repeat the bounded purge."),
                returncode=1,
            )
