"""Bounded retention, audited operator purge, and privacy-preserving erasure ledger.

Every mutation shares ingestion's project lock. Scheduled expiry purge uses no
persistent run tombstones (a closed/revoked upload window prevents recreation).
Tester-scoped operator purges write a hash-only ``PlaytestErasure`` ledger entry
(``sha256(round_id || ":" || tester_uuid)``) retained for at least the 6-month
telemetry window so scheduled purge and backup restores re-delete erased testers.
Time is captured once per job.
"""

import calendar
from collections import defaultdict
from datetime import timedelta
from datetime import timezone as datetime_timezone
import logging
import re
from time import monotonic
import uuid

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models import F, Q, QuerySet, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext as _

from apps.core.models import MaintenanceHeartbeat

from .contract_limits import LIMITS
from .erasure_keys import tester_erasure_hash
from .models import (
    PlaytestBudget,
    PlaytestComment,
    PlaytestErasure,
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
ERASURE_EXPORT_FORMAT = "playtest-lab-erasures"
ERASURE_EXPORT_VERSION = 1
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
logger = logging.getLogger(__name__)


class AccountingMismatch(Exception):
    pass


class PurgeRefused(Exception):
    """Operator purge refused before any write; ``code`` is stable and safe to print."""

    def __init__(self, code):
        self.code = code
        self.result = None
        super().__init__(code)


def retention_expiry(value):
    """Add the contract retention calendar months in UTC, clamping end-of-month days."""
    value = value.astimezone(datetime_timezone.utc)
    month_index = value.year * 12 + value.month - 1 + LIMITS["retention_calendar_months"]
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    return value.replace(year=year, month=month, day=min(value.day, calendar.monthrange(year, month)[1]))


@transaction.atomic
def _upsert_erasure(round_id, tester_hash, reason, created_at, expires_at):
    # Restore imports must wait for admitted uploads too, before publishing the
    # ledger entry and selecting matching runs. Operator purge already owns this lock.
    list(
        PlaytestProject.objects.select_for_update(of=("self",))
        .filter(builds__rounds__pk=round_id)
        .values_list("pk", flat=True)
    )
    existing = PlaytestErasure.objects.filter(round_id=round_id, tester_hash=tester_hash).first()
    if existing is None:
        PlaytestErasure.objects.create(
            round_id=round_id,
            tester_hash=tester_hash,
            reason=reason,
            created_at=created_at,
            expires_at=expires_at,
        )
        return True
    if expires_at > existing.expires_at:
        existing.expires_at = expires_at
        existing.save(update_fields=["expires_at"])
    return False


def _matching_erased_testers(now, pending=None):
    # Join both round and digest so the planner can start at the small active
    # ledger and seek testers through playtest_tester_erasure (no correlated scan).
    active = PlaytestTester.objects.filter(
        round__erasures__tester_hash=F("erasure_hash"),
        round__erasures__expires_at__gt=now,
    ).values("pk")
    if not pending:
        return active
    match = Q(pk__in=active)
    for round_id, hashes in pending.items():
        match |= Q(round_id=round_id, erasure_hash__in=hashes)
    return PlaytestTester.objects.filter(match).values("pk")


def _erased_runs(now, pending=None):
    return PlaytestRun.objects.filter(tester_id__in=_matching_erased_testers(now, pending).values("pk"))


def _erased_run_pairs(now, *, pending=None, exclude_projects=(), after_pk=0, limit):
    query = _erased_runs(now, pending).filter(pk__gt=after_pk).exclude(project_id__in=exclude_projects)
    return list(query.order_by("pk").values_list("project_id", "pk")[:limit])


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


def _purge_group(project_id, ids, now, apply, *, expired_only=True, audit_id=None, erasure=None):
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
        # Operator purges and erasure re-application choose their runs explicitly; scheduled expiry waits for the window.
        eligible = [run for run in candidates if not expired_only or deletable(run, now)]
        counts = charges(eligible)
        counts["blocked_runs"] = len(candidates) - len(eligible)
        counts["testers"] = 0
        counts["erasure_entries"] = 0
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
            if erasure is not None:
                tester_id, reason = erasure
                min_expiry = retention_expiry(now)
                by_round: defaultdict[uuid.UUID, list[object]] = defaultdict(list)
                for run in eligible:
                    by_round[run.round_id].append(run.expires_at)
                for round_id, expiries in by_round.items():
                    ledger_expiry = max([min_expiry, *expiries])
                    _upsert_erasure(
                        round_id,
                        tester_erasure_hash(round_id, tester_id),
                        reason,
                        now,
                        ledger_expiry,
                    )
                    counts["erasure_entries"] += 1
        if apply:
            # The project lock also protects tester creation by ingestion.
            orphan_ids = list(
                PlaytestTester.objects.filter(round__build__project_id=project_id, runs__isnull=True).values_list(
                    "pk", flat=True
                )[:1000]
            )
            counts["testers"] = len(orphan_ids)
            PlaytestTester.objects.filter(pk__in=orphan_ids).delete()
            if audit_id is not None:
                PlaytestOperatorPurge.objects.filter(pk=audit_id).update(
                    deleted_runs=F("deleted_runs") + counts["runs"],
                    deleted_events=F("deleted_events") + counts["events"],
                    deleted_comments=F("deleted_comments") + counts["comments"],
                    released_bytes=F("released_bytes") + counts["bytes"],
                )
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
                "deleted_erasures",
                "erasure_runs_deleted",
                "erasure_runs_remaining",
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
    # Re-apply active erasure ledger entries so restored or re-uploaded runs of erased testers are removed.
    erasure_cursor = 0
    while purged < limit and "time_budget_reached" not in result["failure_codes"]:
        pairs = _erased_run_pairs(
            now,
            exclude_projects=failed_projects,
            after_pk=erasure_cursor,
            limit=limit - purged,
        )
        if not pairs:
            break
        erasure_cursor = pairs[-1][1]
        for start in range(0, len(pairs), batch_size):
            if monotonic() - started >= time_budget:
                result["failure_codes"].append("time_budget_reached")
                break
            grouped = defaultdict(list)
            for project_id, run_id in pairs[start : start + batch_size]:
                if project_id not in failed_projects:
                    grouped[project_id].append(run_id)
            for project_id, ids in grouped.items():
                result["selected_runs"] += len(ids)
                try:
                    counts = _purge_group(project_id, ids, now, apply, expired_only=False)
                except Exception as exc:
                    logger.warning("playtest_purge_batch_failed type=%s", type(exc).__name__)
                    failed_projects.add(project_id)
                    result["failed_batches"] += 1
                    result["failure_codes"].append(
                        "accounting_mismatch" if isinstance(exc, AccountingMismatch) else "purge_batch_failed"
                    )
                    continue
                purged += len(ids)
                result["would_delete_runs"] += counts["runs"]
                result["would_release_bytes"] += counts["bytes"]
                if apply:
                    for name in ("runs", "events", "sessions", "receipts", "comments", "testers"):
                        result["deleted_" + name] += counts[name]
                    result["erasure_runs_deleted"] += counts["runs"]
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
    result["erasure_runs_remaining"] = _erased_runs(now).count()
    result["orphan_testers_remaining"] = PlaytestTester.objects.filter(runs__isnull=True).count()
    if apply:
        for model, field, cutoff, label in (
            (PlaytestRateWindow, "expires_at", now, "rate_windows"),
            (PlaytestTrafficHour, "hour", now - timedelta(days=14), "traffic_hours"),
            (PlaytestErasure, "expires_at", now, "erasures"),
        ):
            ids = list(model.objects.filter(**{field + "__lte": cutoff}).values_list("pk", flat=True)[:1000])
            deleted = model.objects.filter(pk__in=ids, **{field + "__lte": cutoff}).delete()[0]
            result["deleted_" + label] = deleted
    result["duration_ms"] = round((monotonic() - started) * 1000)
    result["failure_codes"] = sorted(set(result["failure_codes"]))
    has_backlog = bool(
        result["expired_remaining"] or result["orphan_testers_remaining"] or result["erasure_runs_remaining"]
    )
    hard_failures = [code for code in result["failure_codes"] if code != "time_budget_reached"]
    progressed = bool(result["deleted_runs"] > 0 or result["deleted_testers"] > 0)
    result["complete"] = not result["failure_codes"] and not result["blocked_runs"] and (not apply or not has_backlog)
    # A bounded pass is "progressing" when it left a backlog without hard errors or blocked runs
    # and deleted at least one expired/erased run or orphan tester.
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


def export_erasures(*, include_expired=False, now=None):
    """Export the erasure ledger with hashes only (never raw tester identifiers)."""
    now = now or timezone.now()
    query = PlaytestErasure.objects.all()
    if not include_expired:
        query = query.filter(expires_at__gt=now)
    entries = [
        {
            "round_id": str(row.round_id),
            "tester_hash": row.tester_hash,
            "reason": row.reason,
            "created_at": row.created_at.isoformat(),
            "expires_at": row.expires_at.isoformat(),
        }
        for row in query.order_by("created_at", "pk")
    ]
    return {
        "format": ERASURE_EXPORT_FORMAT,
        "version": ERASURE_EXPORT_VERSION,
        "exported_at": now.isoformat(),
        "entries": entries,
    }


def parse_erasure_payload(payload):
    """Validate an exported erasure ledger JSON object and return normalized entry dicts."""
    if not isinstance(payload, dict):
        raise ValueError("erasure_ledger_invalid: root must be a JSON object")
    if payload.get("format") != ERASURE_EXPORT_FORMAT or payload.get("version") != ERASURE_EXPORT_VERSION:
        raise ValueError("erasure_ledger_invalid: unsupported format or version")
    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list):
        raise ValueError("erasure_ledger_invalid: entries must be a list")
    valid_reasons = set(PlaytestOperatorPurge.Reason.values)
    parsed = []
    for index, item in enumerate(raw_entries):
        if not isinstance(item, dict):
            raise ValueError(f"erasure_ledger_invalid: entry {index} must be an object")
        try:
            round_id = uuid.UUID(str(item["round_id"]))
        except (KeyError, ValueError, TypeError) as exc:
            raise ValueError(f"erasure_ledger_invalid: entry {index} has invalid round_id") from exc
        tester_hash = item.get("tester_hash")
        if not isinstance(tester_hash, str) or not _SHA256_HEX.match(tester_hash):
            raise ValueError(f"erasure_ledger_invalid: entry {index} has invalid tester_hash")
        reason = item.get("reason")
        if reason not in valid_reasons:
            raise ValueError(f"erasure_ledger_invalid: entry {index} has invalid reason")
        created_at = parse_datetime(str(item.get("created_at", "")))
        expires_at = parse_datetime(str(item.get("expires_at", "")))
        if created_at is None or timezone.is_naive(created_at) or expires_at is None or timezone.is_naive(expires_at):
            raise ValueError(f"erasure_ledger_invalid: entry {index} requires timezone-aware timestamps")
        parsed.append(
            {
                "round_id": round_id,
                "tester_hash": tester_hash,
                "reason": reason,
                "created_at": created_at,
                "expires_at": expires_at,
            }
        )
    return parsed


def apply_erasures(*, payload=None, apply=True, batch_size=10, now=None):
    """Import an optional hash-only erasure ledger and delete all matching runs."""
    if not 1 <= batch_size <= 100:
        raise ValueError("batch-size must be between 1 and 100")
    now = now or timezone.now()
    imported_entries = 0
    skipped_expired = 0
    skipped_unknown_rounds = 0
    pending_map: defaultdict[uuid.UUID, set[str]] = defaultdict(set)
    if payload is not None:
        entries = parse_erasure_payload(payload)
        round_ids = {item["round_id"] for item in entries}
        known_rounds = set(PlaytestRound.objects.filter(pk__in=round_ids).values_list("pk", flat=True))
        for item in entries:
            if item["expires_at"] <= now:
                skipped_expired += 1
                continue
            if item["round_id"] not in known_rounds:
                skipped_unknown_rounds += 1
                continue
            pending_map[item["round_id"]].add(item["tester_hash"])
            if apply:
                _upsert_erasure(
                    item["round_id"],
                    item["tester_hash"],
                    item["reason"],
                    item["created_at"],
                    item["expires_at"],
                )
            imported_entries += 1
    pending = dict(pending_map) if not apply else None
    active = PlaytestErasure.objects.filter(expires_at__gt=now)
    pending_entries = 0
    for round_id, hashes in (pending or {}).items():
        pending_entries += len(hashes)
        active = active.exclude(round_id=round_id, tester_hash__in=hashes)
    result = {
        "mode": "apply" if apply else "dry_run",
        "as_of": now.isoformat(),
        "imported_entries": imported_entries if apply else 0,
        "would_import_entries": imported_entries,
        "active_entries": active.count() + pending_entries,
        "skipped_expired": skipped_expired,
        "skipped_unknown_rounds": skipped_unknown_rounds,
        "selected_runs": 0,
        "would_delete_runs": 0,
        "would_release_bytes": 0,
        **{"deleted_" + name: 0 for name in ("runs", "events", "sessions", "receipts", "comments", "testers")},
        "released_bytes": 0,
        "failed_batches": 0,
        "failure_codes": [],
    }
    cursor = 0
    failed_projects: set[object] = set()
    while True:
        pairs = _erased_run_pairs(
            now, pending=pending, after_pk=cursor, limit=batch_size, exclude_projects=failed_projects
        )
        if not pairs:
            break
        cursor = pairs[-1][1]
        by_project: defaultdict[object, list[int]] = defaultdict(list)
        for project_id, run_id in pairs:
            by_project[project_id].append(run_id)
        for project_id, ids in by_project.items():
            result["selected_runs"] += len(ids)
            try:
                counts = _purge_group(project_id, ids, now, apply, expired_only=False)
            except Exception as exc:
                logger.warning("playtest_erasure_apply_failed type=%s", type(exc).__name__)
                failed_projects.add(project_id)
                result["failed_batches"] += 1
                result["failure_codes"].append(
                    "accounting_mismatch" if isinstance(exc, AccountingMismatch) else "erasure_apply_failed"
                )
                continue
            result["would_delete_runs"] += counts["runs"]
            result["would_release_bytes"] += counts["bytes"]
            if apply:
                for name in ("runs", "events", "sessions", "receipts", "comments", "testers"):
                    result["deleted_" + name] += counts[name]
                result["released_bytes"] += counts["bytes"]
    if apply:
        # Iterator streams project IDs; matching testers and remaining runs stay in SQL.
        orphan_projects = (
            _matching_erased_testers(now)
            .filter(runs__isnull=True)
            .order_by("round__build__project_id")
            .values_list("round__build__project_id", flat=True)
            .distinct()
        )
        for project_id in orphan_projects.iterator(chunk_size=100):
            try:
                result["deleted_testers"] += _purge_group(project_id, [], now, True, expired_only=False)["testers"]
            except Exception as exc:
                logger.warning("playtest_erasure_orphan_cleanup_failed type=%s", type(exc).__name__)
                result["failure_codes"].append("orphan_cleanup_failed")
    result["failure_codes"] = sorted(set(result["failure_codes"]))
    result["remaining_runs"] = _erased_runs(now, pending).count()
    result["complete"] = not result["failure_codes"] and (not apply or result["remaining_runs"] == 0)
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
    the evidence link. Each deletion group, its budget release, any tester-scoped
    erasure ledger row, and its audit counter increment commit or roll back together,
    so committed deletions always match the audit totals even if a later group fails.
    """
    if reason == "player_request" and tester_id is None:
        raise PurgeRefused("player_request_requires_--tester")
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
        "erasure_entries": 0,
        **{"deleted_" + name: 0 for name in ("runs", "events", "sessions", "receipts", "comments", "testers")},
        "released_events": 0,
        "released_bytes": 0,
    }
    erasure = (tester_id, reason) if scope == PlaytestOperatorPurge.Scope.TESTER else None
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
        while ids:
            group = ids[:batch_size]
            ids = ids[batch_size:]
            try:
                counts = _purge_group(
                    project_id,
                    group,
                    now,
                    True,
                    expired_only=False,
                    audit_id=audit.pk,
                    erasure=erasure,
                )
            except Exception as exc:
                # Earlier committed groups stay deleted and counted in ``result`` and the audit row;
                # the failing group rolled back completely.
                logger.warning("playtest_operator_purge_failed type=%s", type(exc).__name__)
                refused = PurgeRefused(
                    "accounting_mismatch" if isinstance(exc, AccountingMismatch) else "purge_batch_failed"
                )
                refused.result = result
                raise refused from None
            result["would_delete_runs"] += counts["runs"]
            result["would_release_bytes"] += counts["bytes"]
            result["erasure_entries"] += counts["erasure_entries"]
            for name in ("runs", "events", "sessions", "receipts", "comments", "testers"):
                result["deleted_" + name] += counts[name]
            result["released_events"] += counts["events"]
            result["released_bytes"] += counts["bytes"]
            if erasure is not None and not ids:
                ids = list(
                    PlaytestRun.objects.filter(project_id=project_id, tester__client_id=tester_id)
                    .order_by("pk")
                    .values_list("pk", flat=True)[:batch_size]
                )
        PlaytestOperatorPurge.objects.filter(pk=audit.pk).update(completed_at=timezone.now())
    return result


def operator_account(username):
    """The active operator account named ``username``, or None."""
    user = get_user_model().objects.filter(**{get_user_model().USERNAME_FIELD: username}).first()
    return user if is_operator(user) else None
