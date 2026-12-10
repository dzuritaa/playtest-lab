import json
import logging

from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import gettext as _

from apps.playtests.summaries import rebuild

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = _("Rebuild unexpired run summaries in bounded batches. Dry-run by default; never opens collection.")

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true", help=_("Persist rebuilt summaries."))
        mode.add_argument("--dry-run", action="store_true", help=_("Simulate without writing (default)."))
        parser.add_argument("--limit", type=int, default=100, help=_("Maximum runs per batch."))
        parser.add_argument("--time-budget", type=float, default=15, help=_("Time budget in seconds."))
        parser.add_argument(
            "--after",
            type=int,
            default=0,
            help=_("Continue a scan: pass the previous next_after until it is null."),
        )
        parser.add_argument(
            "--force", action="store_true", help=_("Also recompute up-to-date summaries within the batch.")
        )
        parser.add_argument(
            "--retry-failed",
            action="store_true",
            help=_("Also retry runs marked as failed; a successful rebuild clears the mark."),
        )

    def handle(self, *args, **options):
        names = ("apply", "limit", "time_budget", "force", "after", "retry_failed")
        try:
            result = rebuild(**{key: options[key] for key in names})
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        except Exception as exc:
            logger.error("playtest_summary_rebuild_unavailable type=%s", type(exc).__name__)
            raise CommandError(
                _("summary_rebuild_failed; check the database and migrations before repeating the batch.")
            ) from None
        self.stdout.write(json.dumps(result))
