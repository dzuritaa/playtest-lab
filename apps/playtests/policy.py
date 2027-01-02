"""Wire ceilings can be tightened; operator policy can be raised within hard bounds."""

import json
from pathlib import Path

from django.conf import settings
from django.core.checks import Error, register
from django.core.exceptions import ImproperlyConfigured
from django.test.signals import setting_changed

from .contract_limits import LIMITS

DEFAULTS = json.loads(Path(__file__).with_name("policy_defaults.json").read_text())
WIRE_KEYS = {
    "max_body_bytes",
    "max_event_bytes",
    "max_events_per_batch",
    "max_json_depth",
    "max_clock_ms",
    "max_comment_characters",
    "max_sequence",
    "max_session_count",
    "max_comments_per_run",
    "max_receipts_per_run",
}
# Operational safety bounds, not advertised client protocol constants.
POLICY_MAXIMA = {
    **{key: 1_000_000 for key in DEFAULTS if key.startswith("requests_")},
    **{key: 1_000_000_000 for key in DEFAULTS if key.startswith("max_project_") and "bytes" not in key},
    **{key: 1_099_511_627_776 for key in DEFAULTS if key.startswith("max_project_") and "bytes" in key},
    "page_size": 1000,
    "max_page_size": 1000,
    "cohort_limit": 100_000,
}
PROJECT_KEYS = {key for key in DEFAULTS if key.startswith(("requests_", "max_project_"))} - {
    "requests_global_per_minute"
}
POLICY_KEYS = WIRE_KEYS | DEFAULTS.keys()


def validate_overrides(overrides, allowed, maxima, label):
    if not isinstance(overrides, dict):
        raise ImproperlyConfigured(f"{label} must be a dictionary.")
    for key, value in overrides.items():
        if key not in allowed or type(value) is not int or not 1 <= value <= maxima[key]:
            raise ImproperlyConfigured(f"Invalid {label} limit: {key!r}.")


def validate_relations(effective):
    if effective["requests_global_per_minute"] <= effective["requests_per_project_per_minute"]:
        raise ImproperlyConfigured("requests_global_per_minute must be greater than requests_per_project_per_minute.")
    if effective["requests_reserved_per_project_per_minute"] > effective["requests_per_project_per_minute"]:
        raise ImproperlyConfigured(
            "requests_reserved_per_project_per_minute must not exceed requests_per_project_per_minute."
        )
    if effective["max_event_bytes"] > effective["max_body_bytes"]:
        raise ImproperlyConfigured("max_event_bytes must not exceed max_body_bytes.")
    if effective["page_size"] > effective["max_page_size"]:
        raise ImproperlyConfigured("page_size must not exceed max_page_size.")


_server_limits_cache = None


def _clear_limits_cache(*, setting=None, **kwargs):
    global _server_limits_cache
    if setting is None or setting == "PLAYTESTS_INGESTION_LIMITS":
        _server_limits_cache = None


setting_changed.connect(_clear_limits_cache)


def _server_limits():
    global _server_limits_cache
    if _server_limits_cache is None:
        overrides = getattr(settings, "PLAYTESTS_INGESTION_LIMITS", {})
        validate_overrides(overrides, POLICY_KEYS, {**LIMITS, **POLICY_MAXIMA}, "PLAYTESTS_INGESTION_LIMITS")
        effective = {**LIMITS, **DEFAULTS, **overrides}
        validate_relations(effective)
        _server_limits_cache = effective
    return _server_limits_cache


def limits(project=None):
    base = _server_limits()
    if project is None:
        return dict(base)
    project_overrides = project.ingestion_limits
    if type(project_overrides) is dict and not project_overrides:
        return dict(base)
    validate_overrides(project_overrides, PROJECT_KEYS, POLICY_MAXIMA, "project ingestion_limits")
    effective = {**base, **project_overrides}
    validate_relations(effective)
    return effective


@register()
def ingestion_policy_check(app_configs, databases=None, **kwargs):
    try:
        limits()
        # Database checks also validate existing tenant overrides after server policy changes.
        if databases:
            from django.db import OperationalError, ProgrammingError

            from .models import PlaytestProject

            for db in databases:
                try:
                    for project in PlaytestProject.objects.using(db).only("ingestion_limits").iterator(chunk_size=100):
                        limits(project)
                except (OperationalError, ProgrammingError):
                    pass  # Fresh database or pending migrations.
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="playtests.E010")]
    return []
