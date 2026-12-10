import json

from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder

from apps.playtests.operations import snapshot


class Command(BaseCommand):
    help = (
        "Diagnóstico solo lectura de retención, cuotas y recepción; salida JSON sin identificadores de tester/partida."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--check",
            action="store_true",
            help="Terminar con error si la purga está retrasada, falla o tiene vencidos pendientes.",
        )

    def handle(self, *args, **options):
        try:
            result = snapshot()
        except Exception:
            raise CommandError("playtest_status_unavailable; comprueba la base y las migraciones.") from None
        self.stdout.write(json.dumps(result, cls=DjangoJSONEncoder, sort_keys=True))
        retention = result["retention"]
        if options["check"] and (
            retention["problems"]
            or retention["last_failure_codes"]
            or retention["expired_runs"]
            or retention["orphan_testers"]
        ):
            raise CommandError("playtest_retention_not_ready; simula y ejecuta la purga acotada.")
