import json
import logging
import uuid

from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import gettext as _

from apps.playtests.models import PlaytestOperatorPurge
from apps.playtests.retention import PurgeRefused, operator_account, operator_purge

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = _(
        "Delete one round's, run's or tester's telemetry before it expires, with an audit record. Dry-run by default."
    )

    def add_arguments(self, parser):
        scope = parser.add_mutually_exclusive_group(required=True)
        scope.add_argument(
            "--round", type=uuid.UUID, help=_("Round UUID; its upload window must be closed or revoked.")
        )
        scope.add_argument("--run", type=int, help=_("Run number as shown in the review screens and export file name."))
        scope.add_argument("--tester", type=uuid.UUID, help=_("Tester UUID from a player's deletion request."))
        parser.add_argument(
            "--reason",
            required=True,
            choices=PlaytestOperatorPurge.Reason.values,
            help=_("Reason code recorded in the audit."),
        )
        parser.add_argument("--operator", help=_("Username of the operator account performing the purge."))
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true", help=_("Delete the data and write the audit record."))
        mode.add_argument("--dry-run", action="store_true", help=_("Report what would be deleted (default)."))
        parser.add_argument("--batch-size", type=int, default=10, help=_("Runs per transaction (1-100)."))

    def handle(self, *args, **options):
        operator = operator_account(options["operator"]) if options["operator"] else None
        try:
            result = operator_purge(
                reason=options["reason"],
                round_id=options["round"],
                run_pk=options["run"],
                tester_id=options["tester"],
                operator=operator,
                apply=options["apply"],
                batch_size=options["batch_size"],
            )
        except PurgeRefused as exc:
            if exc.result is not None:
                self.stdout.write(json.dumps(exc.result, sort_keys=True))
            raise CommandError(
                _("playtest_operator_purge_refused: %(code)s; nothing more was deleted.") % {"code": exc.code}
            ) from None
        except Exception as exc:
            logger.error("playtest_operator_purge_unavailable type=%s", type(exc).__name__)
            raise CommandError(_("playtest_operator_purge_unavailable; check the database and migrations.")) from None
        self.stdout.write(json.dumps(result, sort_keys=True))
