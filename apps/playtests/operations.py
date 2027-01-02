"""Aggregate operational signals. Never record identifiers or payload values."""

from datetime import UTC, timedelta
import logging

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import Count, F, Max, Min, Q, Sum
from django.db.models.functions import Greatest
from django.utils import timezone

from apps.core.models import MaintenanceHeartbeat

from . import summaries
from .models import (
    PlaytestBudget,
    PlaytestComment,
    PlaytestErasure,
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
    if not settings.PLAYTESTS_COLLECTION_ENABLED and not (
        PlaytestRun.objects.exists() or PlaytestTester.objects.exists()
    ):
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


def retention_warnings(*, problems, expired_runs, orphan_testers):
    if not problems and (expired_runs > 0 or orphan_testers > 0):
        return ["playtest_retention_progressing"]
    return []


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
            PlaytestErasure,
            PlaytestRateWindow,
            PlaytestTrafficHour,
        )
    ]


def health_check(now=None):
    now = now or timezone.now()
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    problems = retention_problems(now)
    return {
        "checked_at": now.isoformat(),
        "status": "degraded" if problems else "ok",
        "problems": problems,
    }


def snapshot(now=None):
    now = now or timezone.now()
    expired_stats = PlaytestRun.objects.filter(expires_at__lte=now).aggregate(
        count=Count("pk"),
        oldest=Min("expires_at"),
    )
    expired_runs = expired_stats["count"]
    oldest_expiry = expired_stats["oldest"]
    orphan_testers = PlaytestTester.objects.filter(runs__isnull=True).count()
    beat = MaintenanceHeartbeat.objects.filter(name="purge_playtests").first()
    problems = retention_problems(now)
    warnings = retention_warnings(
        problems=problems,
        expired_runs=expired_runs,
        orphan_testers=orphan_testers,
    )
    pending_summaries = summaries.pending_rebuild(now)
    failed_summaries = summaries.failed_rebuilds(now)
    traffic_fields = [field.name for field in PlaytestTrafficHour._meta.fields if field.name not in ("hour", "max_ms")]
    hours = PlaytestTrafficHour.objects.filter(hour__gte=now - timedelta(hours=24), hour__lte=now)
    totals = {
        name: value or 0
        for name, value in hours.aggregate(
            **{field: Sum(field) for field in traffic_fields},
            max_ms=Max("max_ms"),
        ).items()
    }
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
    project_counts = PlaytestProject.objects.aggregate(
        total=Count("pk"),
        enabled=Count("pk", filter=Q(is_enabled=True, is_archived=False)),
    )
    round_counts = PlaytestRound.objects.aggregate(
        total=Count("pk"),
        paused=Count("pk", filter=Q(collection_paused=True)),
    )
    return {
        "generated_at": now.isoformat(),
        "collection_enabled": settings.PLAYTESTS_COLLECTION_ENABLED,
        "summaries_pending_rebuild": pending_summaries,
        "summaries_failed_rebuild": failed_summaries,
        # Warnings only: summaries are derived data and never fail readiness.
        "warnings": [
            name
            for name, count in (
                ("summaries_pending_rebuild", pending_summaries),
                ("summaries_failed_rebuild", failed_summaries),
            )
            if count
        ],
        "projects": project_counts["total"],
        "enabled_projects": project_counts["enabled"],
        "rounds": round_counts["total"],
        "paused_rounds": round_counts["paused"],
        "retention": {
            "expired_runs": expired_runs,
            "oldest_expiry": oldest_expiry,
            "oldest_expired_age_seconds": max(0, round((now - oldest_expiry).total_seconds())) if oldest_expiry else 0,
            "orphan_testers": orphan_testers,
            "last_run": beat.last_run_at if beat else None,
            "last_success": beat.last_success_at if beat else None,
            "heartbeat_age_seconds": max(0, round((now - beat.last_run_at).total_seconds())) if beat else None,
            "last_success_age_seconds": (
                max(0, round((now - beat.last_success_at).total_seconds())) if beat and beat.last_success_at else None
            ),
            "max_age_minutes": settings.MAINTENANCE_MAX_AGE_MINUTES,
            "last_failure_codes": beat.last_failures if beat else "",
            "problems": problems,
            "warnings": warnings,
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


def format_prometheus(data):
    """Render an aggregate operational snapshot in Prometheus text exposition format (no IDs)."""
    retention = data["retention"]
    stored = data["stored"]
    traffic = data["traffic_last_24_hours"]
    retained = stored["estimated_retained"]
    metrics = [
        (
            "playtest_collection_enabled",
            "Whether global telemetry ingestion is enabled (1=yes, 0=no).",
            int(bool(data["collection_enabled"])),
        ),
        (
            "playtest_summaries_pending_rebuild",
            "Unexpired runs awaiting summary rebuild (warning only).",
            data["summaries_pending_rebuild"],
        ),
        (
            "playtest_summaries_failed_rebuild",
            "Unexpired runs whose summary rebuild failed permanently; retry with --retry-failed (warning only).",
            data["summaries_failed_rebuild"],
        ),
        ("playtest_projects_total", "Total Playtest Lab projects.", data["projects"]),
        ("playtest_projects_enabled", "Enabled non-archived Playtest Lab projects.", data["enabled_projects"]),
        ("playtest_rounds_total", "Total playtest rounds.", data["rounds"]),
        ("playtest_rounds_paused", "Paused playtest rounds.", data["paused_rounds"]),
        (
            "playtest_retention_ready",
            "Whether retention readiness checks pass (1=ready, 0=degraded).",
            int(not retention["problems"]),
        ),
        (
            "playtest_retention_problems_total",
            "Count of active retention readiness problems.",
            len(retention["problems"]),
        ),
        (
            "playtest_retention_warnings_total",
            "Count of active non-fatal retention warnings (e.g. progressing backlog).",
            len(retention["warnings"]),
        ),
        ("playtest_retention_expired_runs", "Expired runs awaiting physical purge.", retention["expired_runs"]),
        ("playtest_retention_orphan_testers", "Orphan testers awaiting cleanup.", retention["orphan_testers"]),
        (
            "playtest_retention_oldest_expired_age_seconds",
            "Age in seconds of the oldest expired run (0 when none).",
            retention["oldest_expired_age_seconds"],
        ),
        (
            "playtest_retention_heartbeat_present",
            "Whether a purge_playtests heartbeat exists (1=yes, 0=no).",
            int(retention["heartbeat_age_seconds"] is not None),
        ),
        ("playtest_stored_runs", "Stored playtest runs.", stored["runs"]),
        ("playtest_stored_events", "Stored playtest events.", stored["events"]),
        ("playtest_stored_comments", "Stored playtest comments.", stored["comments"]),
        ("playtest_stored_testers", "Stored playtest testers.", stored["testers"]),
        ("playtest_stored_retained_events", "Accounted retained events across projects.", retained["events"] or 0),
        (
            "playtest_stored_retained_bytes",
            "Accounted retained bytes across projects.",
            retained["estimated_bytes"] or 0,
        ),
        ("playtest_traffic_24h_requests", "Admitted requests in the last 24 hours.", traffic["requests"]),
        (
            "playtest_traffic_24h_accepted_events",
            "Accepted events in the last 24 hours.",
            traffic["accepted_events"],
        ),
        ("playtest_traffic_24h_rejected", "4xx/5xx responses among admitted requests (24h).", traffic["rejected"]),
        ("playtest_traffic_24h_throttled", "429 responses among admitted requests (24h).", traffic["throttled"]),
        (
            "playtest_traffic_24h_server_errors",
            "5xx responses among admitted requests (24h).",
            traffic["server_errors"],
        ),
        ("playtest_traffic_24h_max_ms", "Maximum admitted request latency in ms (24h).", traffic["max_ms"]),
    ]
    if retention["heartbeat_age_seconds"] is not None:
        metrics.append(
            (
                "playtest_retention_heartbeat_age_seconds",
                "Seconds since the last purge_playtests --apply run.",
                retention["heartbeat_age_seconds"],
            )
        )
    if retention["last_success_age_seconds"] is not None:
        metrics.append(
            (
                "playtest_retention_last_success_age_seconds",
                "Seconds since the last successful or progressing purge_playtests --apply run.",
                retention["last_success_age_seconds"],
            )
        )
    if stored["postgres_relations_bytes"] is not None:
        metrics.append(
            (
                "playtest_postgres_relations_bytes",
                "Total PostgreSQL relation bytes for Playtest Lab telemetry tables.",
                stored["postgres_relations_bytes"],
            )
        )
    if traffic["p95_bucket_upper_ms"] is not None:
        metrics.append(
            (
                "playtest_traffic_24h_p95_bucket_upper_ms",
                "Upper bound of the p95 latency bucket in ms (24h).",
                traffic["p95_bucket_upper_ms"],
            )
        )
    lines = []
    for name, help_text, value in metrics:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} gauge")
        lines.append(f"{name} {value}")
    return "\n".join(lines) + "\n"
