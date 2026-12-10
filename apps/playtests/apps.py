from django.apps import AppConfig


class PlaytestsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.playtests"
    verbose_name = "Playtest Lab"

    def ready(self):
        from django.conf import settings

        from . import checks, policy  # noqa: F401
        from .adapters import configure_registries

        try:
            configure_registries(settings.PLAYTESTS_ADAPTER_REGISTRIES)
        except Exception:
            pass  # E011 and WSGI startup report invalid trusted registries.
