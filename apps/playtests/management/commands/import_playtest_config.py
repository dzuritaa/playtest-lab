"""CLI for ``apps.playtests.importer``: see docs/upgrading-from-gtc-web.md."""

import json

from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import gettext as _

from apps.playtests.importer import Rejected, import_export


class Command(BaseCommand):
    help = _(
        "Import projects, builds and rounds exported from gtc-web with dumpdata, keeping their IDs. "
        "Dry-run unless --apply."
    )

    def add_arguments(self, parser):
        parser.add_argument("export", help=_("Path to the dumpdata JSON exported from gtc-web."))
        parser.add_argument("--apply", action="store_true", help=_("Write the import (one transaction)."))
        parser.add_argument(
            "--include-runs",
            action="store_true",
            help=_("Also import unexpired runs, events, comments and receipts with their original expiry."),
        )

    def handle(self, *args, **options):
        try:
            result = import_export(options["export"], apply=options["apply"], include_runs=options["include_runs"])
        except Rejected as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(json.dumps(result, indent=2, sort_keys=True))
