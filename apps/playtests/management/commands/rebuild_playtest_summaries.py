import json

from django.core.management.base import BaseCommand, CommandError

from apps.playtests.summaries import rebuild


class Command(BaseCommand):
    help = "Reconstruye resúmenes vigentes por bloques. Simula por defecto; nunca abre recepción."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true")
        mode.add_argument("--dry-run", action="store_true", help="Simular sin escribir (predeterminado).")
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--time-budget", type=float, default=15)
        parser.add_argument(
            "--after",
            type=int,
            default=0,
            help="Continuar después de next_after; necesario para varios bloques con --force.",
        )
        parser.add_argument(
            "--force", action="store_true", help="Recalcular también resúmenes actuales dentro del bloque."
        )

    def handle(self, *args, **options):
        try:
            result = rebuild(**{key: options[key] for key in ("apply", "limit", "time_budget", "force", "after")})
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        except Exception:
            raise CommandError(
                "summary_rebuild_failed; comprueba la base y las migraciones antes de repetir el bloque."
            ) from None
        self.stdout.write(json.dumps(result))
