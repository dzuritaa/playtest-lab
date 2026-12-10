"""Operator policy can only tighten the published contract ceilings."""

from django.conf import settings
from django.core.checks import Error, register
from django.core.exceptions import ImproperlyConfigured

from .contract_limits import LIMITS

POLICY_KEYS = {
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
    "requests_global_per_minute",
    "requests_per_project_per_minute",
    "requests_per_run_per_minute",
    "requests_reserved_per_project_per_minute",
    "requests_per_run_burst",
    "max_project_events_per_day",
    "max_project_payload_bytes_per_day",
    "max_project_retained_events",
    "max_project_retained_payload_bytes",
    "page_size",
    "max_page_size",
    "cohort_limit",
}


def limits():
    overrides = getattr(settings, "PLAYTESTS_INGESTION_LIMITS", {})
    if not isinstance(overrides, dict):
        raise ImproperlyConfigured("PLAYTESTS_INGESTION_LIMITS must be a dictionary.")
    for key, value in overrides.items():
        if key not in POLICY_KEYS or type(value) is not int or not 1 <= value <= LIMITS[key]:
            raise ImproperlyConfigured(f"Invalid PLAYTESTS_INGESTION_LIMITS ceiling: {key!r}.")
    effective = {**LIMITS, **overrides}
    if effective["requests_global_per_minute"] <= effective["requests_per_project_per_minute"]:
        raise ImproperlyConfigured(
            "PLAYTESTS_INGESTION_LIMITS must keep requests_global_per_minute greater than "
            "requests_per_project_per_minute."
        )
    return effective


@register()
def ingestion_policy_check(app_configs, **kwargs):
    try:
        limits()
    except ImproperlyConfigured as exc:
        return [Error(str(exc), id="playtests.E010")]
    return []
