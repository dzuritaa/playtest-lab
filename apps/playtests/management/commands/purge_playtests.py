import json

from django.core.management.base import BaseCommand, CommandError

from apps.playtests.retention import purge


class Command(BaseCommand):
    help = "Purga acotada de telemetría vencida. Por defecto simula sin escrituras. Ejemplo: purge_playtests --apply --limit 25."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--apply", action="store_true", help="Borrar datos vencidos y actualizar presupuesto/heartbeat."
        )
        mode.add_argument(
            "--dry-run", action="store_true", help="Simular sin borrar, limpiar ni escribir heartbeat (predeterminado)."
        )
        parser.add_argument("--limit", type=int, default=25, help="Máximo de partidas por ejecución (1–1000).")
        parser.add_argument("--batch-size", type=int, default=1, help="Partidas por grupo transaccional (1–10).")
        parser.add_argument(
            "--time-budget", type=float, default=15, help="Segundos antes de iniciar otro grupo (hasta 120)."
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
        except Exception:
            raise CommandError(
                "playtest_purge_unavailable; comprueba la base y las migraciones, luego vuelve a simular."
            ) from None
        if options["format"] == "json":
            self.stdout.write(json.dumps(result, sort_keys=True))
        else:
            self.stdout.write(
                f"mode={result['mode']} deleted={result['deleted_runs']} would_delete={result['would_delete_runs']} remaining={result['expired_remaining']} complete={result['complete']}"
            )
        if options["apply"] and not result["complete"]:
            raise CommandError("playtest_purge_incomplete; revisa playtest_status y repite la purga acotada.")
