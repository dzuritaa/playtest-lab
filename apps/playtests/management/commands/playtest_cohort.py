"""Local-operator cohort provisioning. One-time passwords go once to a new mode-0600 file."""

import json
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.playtests.cohort_provisioning import (
    CohortError,
    MemberSpec,
    TeamSpec,
    load_cohort,
    provision_cohort,
    provision_cohort_to_file,
)
from apps.playtests.configuration import create_game

__all__ = ["CohortError", "Command", "MemberSpec", "TeamSpec", "create_game", "load_cohort"]


class Command(BaseCommand):
    help = (
        "Provision teams (studios, games, accounts, and project memberships) from a JSON or CSV cohort file. "
        "Writes generated one-time passwords once to a new mode-0600 file, never to stdout or logs."
    )

    def add_arguments(self, parser):
        parser.add_argument("--input", dest="input_path", required=True, help="Path to a .json or .csv cohort file.")
        parser.add_argument(
            "--output",
            dest="output_path",
            help="Path to a new mode-0600 JSON file for generated one-time passwords (required unless --dry-run).",
        )
        parser.add_argument(
            "--reuse-existing",
            action="store_true",
            help="Allow adding members to games and accounts that already exist (re-runs and role changes).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate input and print the provisioning plan without modifying the database or writing files.",
        )

    def handle(self, *args, **options):
        dry_run = bool(options["dry_run"])
        output_path = options.get("output_path")
        if not dry_run and not output_path:
            raise CommandError("Specify --output for a new credentials file, or pass --dry-run.")

        try:
            teams = load_cohort(Path(options["input_path"]))
            if dry_run:
                summary, _ = provision_cohort(
                    teams,
                    dry_run=True,
                    reuse_existing=options["reuse_existing"],
                    create_game_fn=create_game,
                )
            else:
                assert isinstance(output_path, str)
                summary = provision_cohort_to_file(
                    teams,
                    output_path,
                    reuse_existing=options["reuse_existing"],
                    create_game_fn=create_game,
                )
        except (CohortError, ValidationError) as exc:
            raise CommandError(str(exc)) from None

        self.stdout.write(json.dumps(summary, indent=2))
