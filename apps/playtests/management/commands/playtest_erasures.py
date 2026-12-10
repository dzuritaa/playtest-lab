import json
import logging
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.playtests.retention import apply_erasures, export_erasures

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Export or re-apply the hash-only erasure ledger so tester deletions survive backup restores. "
        "Examples: playtest_erasures export --output erasures.json; playtest_erasures apply --input erasures.json."
    )

    def add_arguments(self, parser):
        subparsers = parser.add_subparsers(dest="action", required=True)

        export_parser = subparsers.add_parser("export", help="Export erasure hashes as JSON.")
        export_parser.add_argument(
            "--output",
            help="Write the JSON ledger to this file path (defaults to stdout).",
        )
        export_parser.add_argument(
            "--include-expired",
            action="store_true",
            help="Include expired ledger entries in the export.",
        )

        apply_parser = subparsers.add_parser(
            "apply",
            help="Import an optional erasure ledger file and delete matching runs.",
        )
        apply_parser.add_argument(
            "--input",
            dest="input_path",
            help="Path to a JSON ledger exported by `playtest_erasures export`.",
        )
        apply_parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate and report matching runs without importing or deleting.",
        )
        apply_parser.add_argument(
            "--batch-size",
            type=int,
            default=10,
            help="Runs per transaction (1-100).",
        )

    def handle(self, *args, **options):
        action = options["action"]
        if action == "export":
            try:
                data = export_erasures(include_expired=options["include_expired"])
            except Exception as exc:
                logger.error("playtest_erasures_export_unavailable type=%s", type(exc).__name__)
                raise CommandError("playtest_erasures_export_unavailable; check the database and migrations.") from None
            serialized = json.dumps(data, sort_keys=True)
            if options["output"]:
                Path(options["output"]).write_text(serialized + "\n", encoding="utf-8")
            else:
                self.stdout.write(serialized)
            return

        payload = None
        if options["input_path"]:
            try:
                payload = json.loads(Path(options["input_path"]).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeError) as exc:
                raise CommandError(f"playtest_erasures_read_failed: {type(exc).__name__}") from None
        try:
            result = apply_erasures(
                payload=payload,
                apply=not options["dry_run"],
                batch_size=options["batch_size"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        except Exception as exc:
            logger.error("playtest_erasures_apply_unavailable type=%s", type(exc).__name__)
            raise CommandError("playtest_erasures_apply_unavailable; check the database and migrations.") from None
        self.stdout.write(json.dumps(result, sort_keys=True))
        if not options["dry_run"] and not result["complete"]:
            raise CommandError("playtest_erasures_incomplete; inspect failure_codes and retry.")
