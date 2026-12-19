"""One collection admission rule for configuration readers and ingestion."""

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from .errors import IngestionError
from .operations import retention_problems

RETENTION_CACHE_SECONDS = 5


def _retention_cache_key():
    return f"playtests:retention:{settings.MAINTENANCE_MAX_AGE_MINUTES}"


def clear_retention_cache():
    cache.delete(_retention_cache_key())


def retention_blocked():
    if not settings.MAINTENANCE_MAX_AGE_MINUTES:
        return False
    # Share the result across requests and the locked ingestion recheck.
    return bool(cache.get_or_set(_retention_cache_key(), retention_problems, timeout=RETENTION_CACHE_SECONDS))


def collection_error(round_, *, project=None, now=None, detail=False):
    """Return a stable rejection, or None; round closure retains late uploads."""
    now = now or timezone.now()
    if not settings.PLAYTESTS_COLLECTION_ENABLED:
        return IngestionError("collection_paused", 503, 120)
    deadline = round_.upload_deadline
    if round_.collection_revoked_at or (deadline and now >= deadline):
        return IngestionError("collection_closed", 410)
    project = project if project is not None else round_.build.project
    if (
        not project.is_enabled
        or project.is_archived
        or round_.collection_paused
        or not round_.opened_at
        or now < round_.opened_at
        or not deadline
    ):
        return IngestionError("collection_paused", 503, 120)
    if retention_blocked():
        return IngestionError("retention_paused" if detail else "collection_paused", 503, 120)
    return None
