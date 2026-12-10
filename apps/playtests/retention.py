"""Bounded retention. Every mutation shares ingestion's project lock.

No persistent run tombstones: a revoked/closed upload window must make recreation
impossible before detailed data may be removed. Time is captured once per job.
"""

from collections import defaultdict
from datetime import timedelta
from time import monotonic

from django.db import connection, transaction
from django.db.models import QuerySet, Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.core.models import MaintenanceHeartbeat

from .models import (
    PlaytestBudget,
    PlaytestComment,
    PlaytestEvent,
    PlaytestProject,
    PlaytestRateWindow,
    PlaytestReceipt,
    PlaytestRun,
    PlaytestSession,
    PlaytestTester,
    PlaytestTrafficHour,
)
from .replay import canonical

HEARTBEAT = "purge_playtests"


class AccountingMismatch(Exception):
    pass


def validate_limits(limit, batch_size, time_budget):
    if not 1 <= limit <= 1000:
        raise ValueError(_("limit must be between 1 and 1000"))
    if not 1 <= batch_size <= 10:
        raise ValueError(_("batch-size must be between 1 and 10"))
    if not 0 < time_budget <= 120:
        raise ValueError(_("time-budget must be greater than 0 and up to 120 seconds"))


def charges(runs):
    ids = runs.values("pk") if isinstance(runs, QuerySet) else [run.pk for run in runs]
    events = PlaytestEvent.objects.filter(run_id__in=ids)
    receipts = PlaytestReceipt.objects.filter(run_id__in=ids)
    comments = PlaytestComment.objects.filter(run_id__in=ids)
    payload = events.aggregate(value=Sum("size_bytes"))["value"] or 0
    metadata = receipts.aggregate(value=Sum("metadata_bytes"))["value"] or 0
    payload += sum(
        len(canonical({"comment_id": str(client_id), "text": text}))
        for client_id, text in comments.values_list("client_id", "text").iterator(chunk_size=100)
    )
    return {
        "runs": runs.count() if isinstance(runs, QuerySet) else len(ids),
        "events": events.count(),
        "receipts": receipts.count(),
        "comments": comments.count(),
        "bytes": payload + metadata,
        "sessions": PlaytestSession.objects.filter(run_id__in=ids).count(),
    }


def deletable(run, now):
    deadline = run.round.upload_deadline
    return bool(run.round.collection_revoked_at or (deadline and deadline <= now))


def _purge_group(project_id, ids, now, apply):
    with transaction.atomic():
        projects = PlaytestProject.objects
        if apply and connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '1000ms'")
                cursor.execute("SET LOCAL statement_timeout = '5000ms'")
        if apply:
            projects = projects.select_for_update()
        projects.get(pk=project_id)
        query = PlaytestRun.objects.filter(pk__in=ids, project_id=project_id, expires_at__lte=now).select_related(
            "round"
        )
        if apply:
            query = query.select_for_update(of=("self",))
        candidates = list(query)
        eligible = [run for run in candidates if deletable(run, now)]
        counts = charges(eligible)
        counts["blocked_runs"] = len(candidates) - len(eligible)
        counts["testers"] = 0
        if apply and eligible:
            budget = PlaytestBudget.objects.filter(project_id=project_id).first()
            if budget is None or budget.retained_events < counts["events"] or budget.retained_bytes < counts["bytes"]:
                raise AccountingMismatch()
            keys = [f"run:{project_id}:{run.client_id}" for run in eligible]
            PlaytestRateWindow.objects.filter(pk__in=keys).delete()
            PlaytestRun.objects.filter(pk__in=[run.pk for run in eligible]).delete()
            budget.retained_events -= counts["events"]
            budget.retained_bytes -= counts["bytes"]
            budget.save(update_fields=["retained_events", "retained_bytes"])
        if apply:
            # The project lock also protects tester creation by ingestion.
            orphan_ids = list(
                PlaytestTester.objects.filter(round__build__project_id=project_id, runs__isnull=True).values_list(
                    "pk", flat=True
                )[:1000]
            )
            counts["testers"] = len(orphan_ids)
            PlaytestTester.objects.filter(pk__in=orphan_ids).delete()
        return counts


def purge(*, apply=False, limit=25, batch_size=1, time_budget=15, now=None):
    validate_limits(limit, batch_size, time_budget)
    now = now or timezone.now()
    started = monotonic()
    candidates = list(
        PlaytestRun.objects.filter(expires_at__lte=now)
        .order_by("expires_at", "pk")
        .values_list("project_id", "pk")[:limit]
    )
    result = {
        "mode": "apply" if apply else "dry_run",
        "as_of": now.isoformat(),
        "selected_runs": len(candidates),
        **{
            key: 0
            for key in (
                "deleted_runs",
                "deleted_events",
                "deleted_sessions",
                "deleted_receipts",
                "deleted_comments",
                "deleted_testers",
                "released_bytes",
                "blocked_runs",
                "failed_batches",
                "would_delete_runs",
                "would_release_bytes",
            )
        },
        "failure_codes": [],
    }
    for start in range(0, len(candidates), batch_size):
        if monotonic() - started >= time_budget:
            result["failure_codes"].append("time_budget_reached")
            break
        grouped = defaultdict(list)
        for project_id, run_id in candidates[start : start + batch_size]:
            grouped[project_id].append(run_id)
        for project_id, ids in grouped.items():
            try:
                counts = _purge_group(project_id, ids, now, apply)
            except Exception as exc:
                # Stable codes only: SQL exceptions can contain telemetry/IDs.
                result["failed_batches"] += 1
                result["failure_codes"].append(
                    "accounting_mismatch" if isinstance(exc, AccountingMismatch) else "purge_batch_failed"
                )
                continue
            result["blocked_runs"] += counts["blocked_runs"]
            result["would_delete_runs"] += counts["runs"]
            result["would_release_bytes"] += counts["bytes"]
            if apply:
                for name in ("runs", "events", "sessions", "receipts", "comments", "testers"):
                    result["deleted_" + name] += counts[name]
                result["released_bytes"] += counts["bytes"]
    # Orphans from earlier interrupted/manual removals also need bounded cleanup.
    if apply:
        orphan_projects = list(
            PlaytestTester.objects.filter(runs__isnull=True)
            .values_list("round__build__project_id", flat=True)
            .distinct()[:10]
        )
        for project_id in orphan_projects:
            if monotonic() - started >= time_budget:
                break
            try:
                result["deleted_testers"] += _purge_group(project_id, [], now, True)["testers"]
            except Exception:
                result["failure_codes"].append("orphan_cleanup_failed")
    result["expired_remaining"] = PlaytestRun.objects.filter(expires_at__lte=now).count()
    result["orphan_testers_remaining"] = PlaytestTester.objects.filter(runs__isnull=True).count()
    if apply:
        for model, field, cutoff, label in (
            (PlaytestRateWindow, "expires_at", now, "rate_windows"),
            (PlaytestTrafficHour, "hour", now - timedelta(days=14), "traffic_hours"),
        ):
            ids = list(model.objects.filter(**{field + "__lte": cutoff}).values_list("pk", flat=True)[:1000])
            deleted = model.objects.filter(pk__in=ids, **{field + "__lte": cutoff}).delete()[0]
            result["deleted_" + label] = deleted
    result["duration_ms"] = round((monotonic() - started) * 1000)
    result["failure_codes"] = sorted(set(result["failure_codes"]))
    has_backlog = bool(result["expired_remaining"] or result["orphan_testers_remaining"])
    hard_failures = [code for code in result["failure_codes"] if code != "time_budget_reached"]
    progressed = bool(result["deleted_runs"] > 0 or result["deleted_testers"] > 0)
    result["complete"] = not result["failure_codes"] and not result["blocked_runs"] and (not apply or not has_backlog)
    # A bounded pass is "progressing" when it left a backlog without hard errors or blocked runs
    # and deleted at least one expired run or orphan tester.
    result["progressing"] = bool(
        apply
        and not result["complete"]
        and not hard_failures
        and not result["blocked_runs"]
        and has_backlog
        and progressed
    )
    if apply:
        if result["complete"] or result["progressing"]:
            values = {
                "last_run_at": now,
                "last_success_at": now,
                "last_failures": "",
            }
        else:
            failure_codes = result["failure_codes"] or (
                ["blocked_runs"] if result["blocked_runs"] else ["retention_stalled"]
            )
            values = {
                "last_run_at": now,
                "last_failures": ",".join(failure_codes)[:300],
            }
        MaintenanceHeartbeat.objects.update_or_create(name=HEARTBEAT, defaults=values)
    return result


def reconcile(project_id, *, apply=False):
    """Repair only retained accounting. Daily admission is never refunded."""
    with transaction.atomic():
        if apply and connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '1000ms'")
                cursor.execute("SET LOCAL statement_timeout = '5000ms'")
        projects = PlaytestProject.objects.select_for_update() if apply else PlaytestProject.objects
        project = projects.get(pk=project_id)
        expected = charges(PlaytestRun.objects.filter(project=project))
        budget = PlaytestBudget.objects.filter(project=project).first()
        before = {"events": budget.retained_events if budget else 0, "bytes": budget.retained_bytes if budget else 0}
        if apply:
            if budget is None:
                budget = PlaytestBudget(project=project)
            budget.retained_events, budget.retained_bytes = expected["events"], expected["bytes"]
            budget.save()
        return {
            "mode": "apply" if apply else "dry_run",
            "before": before,
            "expected": {"events": expected["events"], "bytes": expected["bytes"]},
            "daily_counters_changed": False,
        }
