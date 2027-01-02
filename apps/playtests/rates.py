from datetime import timedelta
import math

from django.db import transaction
from django.utils import timezone

from .errors import IngestionError
from .models import PlaytestRateWindow
from .policy import limits


def _consume_rate_locked(key, limit, *, burst, guaranteed, now, capacity):
    window, _ = PlaytestRateWindow.objects.select_for_update().get_or_create(
        key=key,
        defaults={
            "window_started_at": now,
            "refilled_at": now,
            "expires_at": now + timedelta(minutes=2),
            "tokens": capacity,
        },
    )
    now = max(now, window.refilled_at)
    age = max(0, (now - window.window_started_at).total_seconds())
    if age >= 60:
        window.window_started_at, window.count = now, 0
        age = 0
    elapsed = max(0, (now - window.refilled_at).total_seconds())
    window.tokens = min(capacity, window.tokens + elapsed * limit / 60)
    blocked = False
    retry = 60
    if window.count >= limit:
        blocked, retry = True, max(1, math.ceil(60 - age))
    elif burst and window.tokens < 1:
        blocked, retry = True, max(1, math.ceil((1 - window.tokens) * 60 / limit))
    if not blocked:
        window.count += 1
        if burst:
            window.tokens -= 1
        window.refilled_at = now
        window.expires_at = now + timedelta(minutes=2)
        window.save()
    if blocked and not guaranteed:
        raise IngestionError("quota_exceeded", 429, retry)
    return window.count


def consume_rate(key, limit, *, burst=False, guaranteed=False, now=None, capacity=None, atomic=True):
    """One bounded row per key, serialized across workers; denied calls don't extend it."""
    now = now or timezone.now()
    capacity = limits()["requests_per_run_burst"] if capacity is None else capacity
    if atomic:
        with transaction.atomic():
            return _consume_rate_locked(key, limit, burst=burst, guaranteed=guaranteed, now=now, capacity=capacity)
    return _consume_rate_locked(key, limit, burst=burst, guaranteed=guaranteed, now=now, capacity=capacity)


def cleanup_rate_windows(now=None):
    """Bound cleanup to 32 expired keys; no accumulation of expired UUID keys."""
    now = now or timezone.now()
    keys = list(PlaytestRateWindow.objects.filter(expires_at__lt=now).values_list("pk", flat=True)[:32])
    if keys:
        PlaytestRateWindow.objects.filter(pk__in=keys, expires_at__lt=now).delete()
