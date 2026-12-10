"""Django system checks for Playtest Lab deployment settings."""

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError, ProgrammingError
from django.utils import timezone

from .policy import ingestion_policy_check
from .receiver import valid_origin


def _is_valid_allowed_origin(origin):
    return (
        isinstance(origin, str)
        and origin == origin.strip()
        and "*" not in origin
        and not any(ch.isspace() for ch in origin)
        and valid_origin(origin)
    )


@register(Tags.security)
def check_allowed_origins(app_configs, **kwargs):
    origins = getattr(settings, "PLAYTESTS_ALLOWED_ORIGINS", [])
    if not isinstance(origins, (list, tuple, set)):
        return [
            Error(
                "PLAYTESTS_ALLOWED_ORIGINS must be a list of exact HTTPS origins.",
                hint="Provide comma-separated exact origins such as 'https://html-classic.itch.zone'.",
                id="playtests.E001",
            )
        ]
    errors = []
    for entry in origins:
        if not _is_valid_allowed_origin(entry):
            errors.append(
                Error(
                    f"Invalid PLAYTESTS_ALLOWED_ORIGINS entry: {entry!r}.",
                    hint=(
                        "Use exact HTTPS origins formatted as 'https://host[:port]' with no trailing slash, "
                        "path, query, fragment, credentials, or wildcards."
                    ),
                    id="playtests.E001",
                )
            )
    return errors


@register(Tags.security)
def check_open_round_origins(app_configs, databases=None, **kwargs):
    if not databases or not getattr(settings, "PLAYTESTS_COLLECTION_ENABLED", False):
        return []
    origins = getattr(settings, "PLAYTESTS_ALLOWED_ORIGINS", [])
    allowed = set(origins) if isinstance(origins, (list, tuple, set)) else set()
    from .models import PlaytestRound

    now = timezone.now()
    warnings = []
    for db in databases:
        try:
            rounds = (
                PlaytestRound.objects.using(db)
                .filter(
                    collection_paused=False,
                    collection_revoked_at__isnull=True,
                    build__project__is_enabled=True,
                    build__project__is_archived=False,
                )
                .exclude(browser_origin="")
                .only("browser_origin", "opened_at", "closes_at", "closed_at")
            )
            missing = sorted(
                {
                    round_.browser_origin
                    for round_ in rounds
                    if (round_.upload_deadline is None or round_.upload_deadline > now)
                    and round_.browser_origin not in allowed
                }
            )
        except (OperationalError, ProgrammingError):
            continue
        for origin in missing:
            warnings.append(
                Warning(
                    f"Active round browser_origin {origin!r} is missing from PLAYTESTS_ALLOWED_ORIGINS.",
                    hint="Add this exact HTTPS origin to PLAYTESTS_ALLOWED_ORIGINS or pause/close the round.",
                    id="playtests.W001",
                )
            )
    return warnings


def validate_startup_config():
    """Enforce non-DB deployment checks during WSGI startup so Gunicorn fails fast."""
    errors = [*check_allowed_origins(None), *ingestion_policy_check(None)]
    if errors:
        detail = "; ".join(f"{item.id}: {item.msg}" for item in errors)
        raise ImproperlyConfigured(detail)
