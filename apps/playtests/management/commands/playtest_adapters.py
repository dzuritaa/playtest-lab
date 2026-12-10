"""Read-only preflight for upgrading to the core-only distribution."""

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.playtests.adapters import load_adapters
from apps.playtests.models import PlaytestBuild


class Command(BaseCommand):
    help = "List installed and required adapters; --check fails when stored builds cannot be read/replayed."

    def add_arguments(self, parser):
        parser.add_argument("--check", action="store_true")

    def handle(self, *args, **options):
        installed = sorted(load_adapters(settings.PLAYTESTS_ADAPTER_REGISTRIES))
        required = sorted(set(PlaytestBuild.objects.values_list("adapter", flat=True)))
        missing = sorted(set(required) - set(installed))
        self.stdout.write(
            json.dumps({"ok": not missing, "installed": installed, "required": required, "missing": missing})
        )
        if missing and options["check"]:
            raise CommandError("missing_adapters: install required packages before upgrading")
