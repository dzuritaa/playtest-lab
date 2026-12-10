"""One collection admission rule for configuration readers and ingestion."""

from django.conf import settings
from django.utils import timezone

from .errors import IngestionError


def collection_error(round_, *, project=None, now=None):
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
    return None
