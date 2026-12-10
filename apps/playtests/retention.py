"""Bounded retention. Every mutation shares ingestion's project lock.

No persistent run tombstones: a revoked/closed upload window must make recreation
impossible before detailed data may be removed. Time is captured once per job.
"""

from collections import defaultdict
from datetime import timedelta
import logging
from time import monotonic

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models import F, Q, QuerySet, Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.core.models import MaintenanceHeartbeat

from .models import (
    PlaytestBudget,
    PlaytestComment,
    PlaytestEvent,
    PlaytestOperatorPurge,
    PlaytestProject,
    PlaytestRateWindow,
    PlaytestReceipt,
    PlaytestRound,
    PlaytestRun,
    PlaytestSession,
    PlaytestTester,
    PlaytestTrafficHour,
)
from .permissions import is_operator
from .replay import canonical

HEARTBEAT = "purge_playtests"
logger = logging.getLogger(__name__)


class AccountingMismatch(Exception):
    pass


class PurgeRefused(Exception):
    """Operator purge refused before any write; ``code`` is stable and safe to print."""

    def __init__(self, code):
        self.code = code
        self.result = None
        super().__init__(code)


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


def closed_window(now, prefix="round__"):
    """Q twin of ``deletable``: the round can no longer accept (re)uploads."""
    late = now - timedelta(days=PlaytestRound.LATE_UPLOAD_DAYS)
    return Q(**{prefix + "collection_revoked_at__isnull": False}) | (
        Q(**{prefix + "opened_at__isnull": False})
        & (
            Q(**{prefix + "closed_at__lte": late})
            | Q(**{prefix + "closed_at__isnull": True, prefix + "closes_at__lte": late})
        )
    )


def _purge_group(project_id, ids, now, apply, *, expired_only=True):
    with transaction.atomic():
        projects = PlaytestProject.objects
        if apply and connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '1000ms'")
                cursor.execute("SET LOCAL statement_timeout = '5000ms'")
        if apply:
            projects = projects.select_for_update()
        projects.get(pk=project_id)
        query = PlaytestRun.objects.filter(pk__in=ids, project_id=project_id).select_related("round")
        if expired_only:
            query = query.filter(expires_at__lte=now)
        if apply:
            query = query.select_for_update(of=("self",))
        candidates = list(query)
        # Operator purges choose their runs explicitly; scheduled purge waits for the window.
        eligible = [run for run in candidates if not expired_only or deletable(run, now)]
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
    expired = PlaytestRun.objects.filter(expires_at__lte=now)
    # Runs whose round could still accept uploads are never selected; they are reported
    # as blocked (readiness fails closed) without occupying the batch of other runs.
    eligible = expired.filter(closed_window(now))
    result = {
        "mode": "apply" if apply else "dry_run",
        "as_of": now.isoformat(),
        "selected_runs": 0,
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
    result["blocked_runs"] = expired.exclude(closed_window(now)).count()
    # A failing project is skipped for the rest of the pass and its runs do not count
    # against ``limit``, so it can never hold back other projects' expired runs.
    failed_projects: set[object] = set()
    cursor = None
    purged = 0
    while purged < limit and "time_budget_reached" not in result["failure_codes"]:
        query = eligible.exclude(project_id__in=failed_projects)
        if cursor:
            query = query.filter(Q(expires_at__gt=cursor[0]) | Q(expires_at=cursor[0], pk__gt=cursor[1]))
        page = list(query.order_by("expires_at", "pk").values_list("project_id", "pk", "expires_at")[: limit - purged])
        if not page:
            break
        cursor = page[-1][2], page[-1][1]
        for start in range(0, len(page), batch_size):
            if monotonic() - started >= time_budget:
                result["failure_codes"].append("time_budget_reached")
                break
            grouped = defaultdict(list)
            for project_id, run_id, _expiry in page[start : start + batch_size]:
                if project_id not in failed_projects:
                    grouped[project_id].append(run_id)
            for project_id, ids in grouped.items():
                result["selected_runs"] += len(ids)
                try:
                    counts = _purge_group(project_id, ids, now, apply)
                except Exception as exc:
                    # Stable codes only: SQL exceptions can contain telemetry/IDs. Log the type.
                    logger.warning("playtest_purge_batch_failed type=%s", type(exc).__name__)
                    failed_projects.add(project_id)
                    result["failed_batches"] += 1
                    result["failure_codes"].append(
                        "accounting_mismatch" if isinstance(exc, AccountingMismatch) else "purge_batch_failed"
                    )
                    continue
                purged += len(ids)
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
            except Exception as exc:
                logger.warning("playtest_purge_orphan_cleanup_failed type=%s", type(exc).__name__)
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


def operator_runs(*, round_id=None, run_pk=None, tester_id=None, now):
    """Resolve exactly one operator purge scope to (scope, round or None, runs queryset)."""
    if sum(value is not None for value in (round_id, run_pk, tester_id)) != 1:
        raise PurgeRefused("choose_one_scope")
    if round_id is not None:
        round_ = PlaytestRound.objects.filter(pk=round_id).first()
        if round_ is None:
            raise PurgeRefused("round_not_found")
        # Without tombstones a deleted run could be re-sent; close the round's window first.
        if not PlaytestRound.objects.filter(closed_window(now, prefix=""), pk=round_.pk).exists():
            raise PurgeRefused("round_still_collecting")
        return PlaytestOperatorPurge.Scope.ROUND, round_, PlaytestRun.objects.filter(round=round_)
    if run_pk is not None:
        runs = PlaytestRun.objects.filter(pk=run_pk)
        if not runs.exists():
            raise PurgeRefused("run_not_found")
        return PlaytestOperatorPurge.Scope.RUN, None, runs
    runs = PlaytestRun.objects.filter(tester__client_id=tester_id)
    if not runs.exists():
        raise PurgeRefused("tester_not_found")
    return PlaytestOperatorPurge.Scope.TESTER, None, runs


def operator_purge(
    *, reason, round_id=None, run_pk=None, tester_id=None, operator=None, apply=False, batch_size=10, now=None
):
    """Delete one round's, run's or tester's telemetry before expiry, with an audit row per project.

    Same lock order and accounting as scheduled purge: retained events and bytes are
    released, daily counters are not refunded, decisions keep their text and lose only
    the evidence link. The audit row is written before deleting and updated per group,
    so every committed deletion is accounted for even if the command stops halfway.
    """
    if reason not in PlaytestOperatorPurge.Reason.values:
        raise PurgeRefused("invalid_reason")
    if not 1 <= batch_size <= 100:
        raise PurgeRefused("invalid_batch_size")
    if apply and not is_operator(operator):
        raise PurgeRefused("operator_required")
    now = now or timezone.now()
    scope, round_, runs = operator_runs(round_id=round_id, run_pk=run_pk, tester_id=tester_id, now=now)
    rows = list(runs.order_by("project_id", "pk").values_list("project_id", "round_id", "pk"))
    by_project: defaultdict[object, list[tuple[object, int]]] = defaultdict(list)
    for project_id, run_round_id, pk in rows:
        by_project[project_id].append((run_round_id, pk))
    result = {
        "mode": "apply" if apply else "dry_run",
        "scope": scope,
        "reason": reason,
        "projects": len(by_project),
        "selected_runs": len(rows),
        # Run and tester scopes may target open rounds; a client may still re-send batches there.
        "rounds_still_collecting": runs.exclude(closed_window(now)).values("round_id").distinct().count(),
        "would_delete_runs": 0,
        "would_release_bytes": 0,
        "audit_ids": [],
        **{"deleted_" + name: 0 for name in ("runs", "events", "sessions", "receipts", "comments", "testers")},
        "released_events": 0,
        "released_bytes": 0,
    }
    for project_id, members in by_project.items():
        ids = [pk for _round_id, pk in members]
        if not apply:
            counts = charges(PlaytestRun.objects.filter(pk__in=ids))
            result["would_delete_runs"] += counts["runs"]
            result["would_release_bytes"] += counts["bytes"]
            continue
        audit = PlaytestOperatorPurge.objects.create(
            operator=operator,
            operator_username=operator.get_username(),
            reason=reason,
            scope=scope,
            project_id=project_id,
            round_id=round_.pk if round_ else members[0][0] if scope == PlaytestOperatorPurge.Scope.RUN else None,
        )
        result["audit_ids"].append(audit.pk)
        for start in range(0, len(ids), batch_size):
            try:
                counts = _purge_group(project_id, ids[start : start + batch_size], now, True, expired_only=False)
            except Exception as exc:
                # Committed groups stay deleted and counted in ``result`` and the audit row.
                logger.warning("playtest_operator_purge_failed type=%s", type(exc).__name__)
                refused = PurgeRefused(
                    "accounting_mismatch" if isinstance(exc, AccountingMismatch) else "purge_batch_failed"
                )
                refused.result = result
                raise refused from None
            PlaytestOperatorPurge.objects.filter(pk=audit.pk).update(
                deleted_runs=F("deleted_runs") + counts["runs"],
                deleted_events=F("deleted_events") + counts["events"],
                deleted_comments=F("deleted_comments") + counts["comments"],
                released_bytes=F("released_bytes") + counts["bytes"],
            )
            result["would_delete_runs"] += counts["runs"]
            result["would_release_bytes"] += counts["bytes"]
            for name in ("runs", "events", "sessions", "receipts", "comments", "testers"):
                result["deleted_" + name] += counts[name]
            result["released_events"] += counts["events"]
            result["released_bytes"] += counts["bytes"]
        PlaytestOperatorPurge.objects.filter(pk=audit.pk).update(completed_at=timezone.now())
    return result


def operator_account(username):
    """The active operator account named ``username``, or None."""
    user = get_user_model().objects.filter(**{get_user_model().USERNAME_FIELD: username}).first()
    return user if is_operator(user) else None
