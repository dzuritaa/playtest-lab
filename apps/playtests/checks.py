"""Django system checks for Playtest Lab deployment settings."""

import os
from pathlib import Path
import tempfile

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError, ProgrammingError, connections
from django.utils import timezone

from .adapters import load_adapters, validate_adapters, validate_registry_apps
from .origins import valid_origin
from .policy import ingestion_policy_check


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
        if not valid_origin(entry):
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


@register()
def check_adapter_registries(app_configs, **kwargs):
    try:
        validate_registry_apps(getattr(settings, "PLAYTESTS_ADAPTER_REGISTRIES", []))
        validate_adapters(load_adapters(getattr(settings, "PLAYTESTS_ADAPTER_REGISTRIES", [])))
    except Exception as exc:  # Trusted plug-ins must fail as E011, including import/template errors.
        return [Error(f"Invalid adapter registries: {exc}", id="playtests.E011")]
    return []


@register(Tags.database)
def check_stored_adapters(app_configs, databases=None, **kwargs):
    """Fail before serving existing builds whose optional implementation is absent."""
    from .models import PlaytestBuild

    if not databases:
        return []
    try:
        known = load_adapters(getattr(settings, "PLAYTESTS_ADAPTER_REGISTRIES", []))
    except Exception:
        return []  # E011 owns invalid trusted registries; do not replace it with a traceback.
    errors = []
    for alias in databases or []:
        try:
            if PlaytestBuild._meta.db_table not in connections[alias].introspection.table_names():
                continue
            required = set(PlaytestBuild.objects.using(alias).values_list("adapter", flat=True).distinct())
        except (OperationalError, ProgrammingError):
            # Unreachable DB at boot: /readyz/ reports it and `migrate` still enforces E012 before deploy.
            continue
        missing = sorted(required - set(known))
        if missing:
            errors.append(
                Error(
                    "Stored builds require missing adapters: " + ", ".join(missing),
                    hint="Install their reference/external packages and set PLAYTESTS_ADAPTER_REGISTRIES before restarting. Do not delete historical records.",
                    id="playtests.E012",
                )
            )
    return errors


@register(Tags.security)
def check_allowed_hosts_configured(app_configs, **kwargs):
    if not getattr(settings, "DEBUG", False) and not getattr(settings, "ALLOWED_HOSTS", None):
        return [
            Error(
                "ALLOWED_HOSTS is empty while DEBUG is False; every non-healthcheck request will return 400.",
                hint="Set PUBLIC_BASE_URL (for example https://playtests.example.com) or DJANGO_ALLOWED_HOSTS.",
                id="playtests.E013",
            )
        ]
    return []


@register(Tags.security, deploy=True)
def check_build_root_writable(app_configs, **kwargs):
    raw_root = getattr(settings, "PLAYTESTS_BUILD_ROOT", "")
    if not raw_root or getattr(settings, "PLAYTESTS_LOCAL_ONLY", False):
        return []
    root = Path(raw_root)
    if not root.is_dir():
        return [
            Warning(
                f"PLAYTESTS_BUILD_ROOT ({root}) does not exist or is not a directory.",
                hint="Create the directory or mount a writable volume owned by the runtime UID (10001 in Docker).",
                id="playtests.W004",
            )
        ]
    try:
        with tempfile.TemporaryFile(dir=root):
            pass
    except OSError as exc:
        uid = os.getuid() if hasattr(os, "getuid") else "current user"
        return [
            Warning(
                f"PLAYTESTS_BUILD_ROOT ({root}) is not writable by UID {uid}: {exc}.",
                hint="Ensure the mounted volume is writable by the container user (chown 10001:10001 in Docker).",
                id="playtests.W004",
            )
        ]
    return []


def validate_startup_config():
    """Validate deployment resources and required stored adapters before serving traffic."""
    errors = [
        *check_allowed_hosts_configured(None),
        *check_allowed_origins(None),
        *ingestion_policy_check(None),
        *check_adapter_registries(None),
    ]
    if not errors:
        errors.extend(check_stored_adapters(None, databases=["default"]))
    if errors:
        detail = "; ".join(f"{item.id}: {item.msg}" for item in errors)
        raise ImproperlyConfigured(detail)
