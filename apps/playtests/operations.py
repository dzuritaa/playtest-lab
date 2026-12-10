"""Aggregate operational signals. Never record identifiers or payload values."""

from datetime import UTC, timedelta
import logging

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import F, Max, Min, Sum
from django.db.models.functions import Greatest
from django.utils import timezone

from apps.core.models import MaintenanceHeartbeat

from .models import (
    PlaytestBudget,
    PlaytestComment,
    PlaytestEvent,
    PlaytestProject,
    PlaytestRateWindow,
    PlaytestReceipt,
    PlaytestRound,
    PlaytestRun,
    PlaytestRunState,
    PlaytestSession,
    PlaytestTester,
    PlaytestTrafficHour,
)

logger = logging.getLogger(__name__)
BUCKETS = ((50, "lt50"), (100, "lt100"), (250, "lt250"), (500, "lt500"), (1000, "lt1000"), (2500, "lt2500"))


def observe(*, method, status, received_bytes, accepted_events, accepted_payload_bytes, duration_ms, now=None):
    now = (now or timezone.now()).astimezone(UTC)
    hour = now.replace(minute=0, second=0, microsecond=0)
    milliseconds = max(0, round(duration_ms))
    bucket = next((name for ceiling, name in BUCKETS if milliseconds < ceiling), "ge2500")
    increments = {
        "requests": 1,
        "posts": int(method == "POST"),
        "received_bytes": max(0, received_bytes),
        "accepted_events": accepted_events,
        "accepted_payload_bytes": accepted_payload_bytes,
        "duplicates": int(status == 200 and method == "POST"),
        "rejected": int(status >= 400),
        "conflicts": int(status == 409),
        "throttled": int(status == 429),
        "server_errors": int(status >= 500),
        "total_ms": milliseconds,
        bucket: 1,
    }
    try:
        # A savepoint keeps a failed observation from poisoning an outer test/request transaction.
        with transaction.atomic():
            row, _ = PlaytestTrafficHour.objects.get_or_create(hour=hour)
            PlaytestTrafficHour.objects.filter(pk=row.pk).update(
                **{name: F(name) + value for name, value in increments.items()},
                max_ms=Greatest(F("max_ms"), milliseconds),
            )
    except DatabaseError:
        # The durable receipt must not become a failed upload because diagnostics failed.
        logger.warning("playtest_observation_unavailable")


def retention_problems(now=None, max_age=None):
    now = now or timezone.now()
    max_age = settings.MAINTENANCE_MAX_AGE_MINUTES if max_age is None else max_age
    if not max_age:
        return []
    has_data = PlaytestRun.objects.exists() or PlaytestTester.objects.exists()
    if not settings.PLAYTESTS_COLLECTION_ENABLED and not has_data:
        return []
    cutoff = now - timedelta(minutes=max_age)
    beat = MaintenanceHeartbeat.objects.filter(name="purge_playtests").first()
    problems = []
    if beat is None or beat.last_run_at < cutoff or beat.last_success_at is None or beat.last_success_at < cutoff:
        problems.append("playtest_purge_stale")
    if beat and beat.last_failures:
        problems.append("playtest_purge_failed")
    if PlaytestRun.objects.filter(expires_at__lte=cutoff).exists():
        problems.append("playtest_retention_backlog")
    return problems


def postgres_relation_tables():
    return [
        model._meta.db_table
        for model in (
            PlaytestRun,
            PlaytestRunState,
            PlaytestSession,
            PlaytestEvent,
            PlaytestComment,
            PlaytestReceipt,
            PlaytestTester,
            PlaytestRateWindow,
            PlaytestTrafficHour,
        )
    ]


def snapshot(now=None):
    now = now or timezone.now()
    expired = PlaytestRun.objects.filter(expires_at__lte=now)
    beat = MaintenanceHeartbeat.objects.filter(name="purge_playtests").first()
    traffic_fields = [field.name for field in PlaytestTrafficHour._meta.fields if field.name not in ("hour", "max_ms")]
    hours = PlaytestTrafficHour.objects.filter(hour__gte=now - timedelta(hours=24), hour__lte=now)
    totals = {
        name: value or 0 for name, value in hours.aggregate(**{field: Sum(field) for field in traffic_fields}).items()
    }
    totals["max_ms"] = hours.aggregate(value=Max("max_ms"))["value"] or 0
    totals["mean_ms"] = round(totals["total_ms"] / totals["requests"], 2) if totals["requests"] else None
    cumulative = 0
    totals["p95_bucket_upper_ms"] = None
    for ceiling, name in BUCKETS:
        cumulative += totals[name]
        if totals["requests"] and cumulative >= totals["requests"] * 0.95:
            totals["p95_bucket_upper_ms"] = ceiling
            break
    physical = None
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT SUM(pg_total_relation_size(t::regclass)) FROM unnest(%s::text[]) AS t",
                [postgres_relation_tables()],
            )
            value = cursor.fetchone()[0]
            physical = int(value) if value is not None else None
    budgets = PlaytestBudget.objects.aggregate(events=Sum("retained_events"), estimated_bytes=Sum("retained_bytes"))
    today = PlaytestBudget.objects.filter(quota_day=now.date()).aggregate(
        events=Sum("daily_events"), estimated_bytes=Sum("daily_bytes")
    )
    return {
        "generated_at": now.isoformat(),
        "collection_enabled": settings.PLAYTESTS_COLLECTION_ENABLED,
        "projects": PlaytestProject.objects.count(),
        "enabled_projects": PlaytestProject.objects.filter(is_enabled=True, is_archived=False).count(),
        "rounds": PlaytestRound.objects.count(),
        "paused_rounds": PlaytestRound.objects.filter(collection_paused=True).count(),
        "retention": {
            "expired_runs": expired.count(),
            "oldest_expiry": expired.aggregate(value=Min("expires_at"))["value"],
            "orphan_testers": PlaytestTester.objects.filter(runs__isnull=True).count(),
            "last_run": beat.last_run_at if beat else None,
            "last_success": beat.last_success_at if beat else None,
            "last_failure_codes": beat.last_failures if beat else "",
            "problems": retention_problems(now),
        },
        "stored": {
            "runs": PlaytestRun.objects.count(),
            "sessions": PlaytestSession.objects.count(),
            "events": PlaytestEvent.objects.count(),
            "comments": PlaytestComment.objects.count(),
            "testers": PlaytestTester.objects.count(),
            "estimated_retained": budgets,
            "estimated_ingested_today_utc": today,
            "postgres_relations_bytes": physical,
        },
        "traffic_last_24_hours": totals,
        "traffic_scope": "global-admitted POSTs only; CORS/paused/global-denied requests do not write metrics; received bytes are bounded bytes read; latency excludes observation write",
    }
