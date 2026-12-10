import json
import uuid

from django.core.management.base import BaseCommand, CommandError

from apps.playtests.retention import reconcile


class Command(BaseCommand):
    help = "Reconciliar cuotas retenidas de un proyecto; no borra detalle ni devuelve cuota diaria. Simula por defecto."

    def add_arguments(self, parser):
        parser.add_argument("--project", required=True, help="UUID del proyecto de Playtest Lab (no del portafolio).")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true")
        mode.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        try:
            project_id = uuid.UUID(options["project"])
        except ValueError:
            raise CommandError("project inválido; usa un UUID de proyecto del Lab.") from None
        try:
            result = reconcile(project_id, apply=options["apply"])
        except Exception:
            raise CommandError(
                "playtest_reconciliation_unavailable; revisa el proyecto, las migraciones y la base."
            ) from None
        self.stdout.write(json.dumps(result, sort_keys=True))
