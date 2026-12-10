from django.apps import AppConfig


class PlaytestsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.playtests"
    verbose_name = "Playtest Lab"

    def ready(self):
        from . import checks, policy  # noqa: F401
