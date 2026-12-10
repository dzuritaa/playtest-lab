import json

from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import gettext as _

from apps.playtests.summaries import rebuild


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
            help=_("Resume after next_after; required for multiple batches with --force."),
        )
        parser.add_argument(
            "--force", action="store_true", help=_("Also recompute up-to-date summaries within the batch.")
        )

    def handle(self, *args, **options):
        try:
            result = rebuild(**{key: options[key] for key in ("apply", "limit", "time_budget", "force", "after")})
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        except Exception:
            raise CommandError(
                _("summary_rebuild_failed; check the database and migrations before repeating the batch.")
            ) from None
        self.stdout.write(json.dumps(result))
