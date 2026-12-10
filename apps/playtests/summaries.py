"""Disposable derived summaries and their bounded rebuild.

A rebuild reads and replays a run without any lock, then takes the project row
FOR UPDATE only to store the result, and stores nothing if the run changed in the
meantime. Ingestion holds the same row FOR SHARE, so a stored summary always
matches the events committed when it was written.
"""

from contextlib import contextmanager
import logging
import re
from time import monotonic

from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from . import replay as replay_lib
from .adapters import ADAPTERS, descriptor, get_adapter
from .contract_limits import LIMITS
from .errors import ContractViolation
from .models import PlaytestEvent, PlaytestProject, PlaytestRun

logger = logging.getLogger(__name__)
SAFE_CODE = re.compile(r"^[a-z0-9_]{1,40}$")


def current(run):
    return bool(
        run.summary
        and run.rebuild_failed_at is None
        and run.summary_version == get_adapter(run.round.build.adapter).SUMMARY_VERSION
    )


def observed_summary(run):
    if current(run):
        return dict(run.summary)
    # An unavailable summary contains no invented gameplay observations.
    return {"summary_unavailable": True, "coverage": run.coverage}


def available_runs(runs, adapter):
    return runs.filter(summary_version=descriptor(adapter).summary_version, rebuild_failed_at__isnull=True).exclude(
        summary={}
    )


def up_to_date():
    """Runs whose stored summary_version matches a registered adapter's current version.

    Single-table predicate over indexed ``summary_version``, ``expires_at``, and
    ``rebuild_failed_at`` columns (backed by ``playtest_run_summary_active`` and
    ``playtest_run_summary_failed``): no table joins and no JSON comparisons. Any
    adapter ``SUMMARY_VERSION`` bump automatically marks older runs pending.
    """
    versions = sorted({get_adapter(name).SUMMARY_VERSION for name in ADAPTERS})
    return Q(summary_version__in=versions, rebuild_failed_at__isnull=True)


def failed_rebuild():
    return Q(rebuild_failed_at__isnull=False)


def pending_rebuild(now=None):
    """Unexpired runs whose summary is missing, stale or deferred, excluding failed ones (status hook)."""
    return (
        PlaytestRun.objects.filter(expires_at__gt=now or timezone.now())
        .exclude(up_to_date())
        .exclude(failed_rebuild())
        .count()
    )


def failed_rebuilds(now=None):
    """Unexpired runs whose last rebuild failed permanently and still lack a current summary."""
    return (
        PlaytestRun.objects.filter(failed_rebuild(), expires_at__gt=now or timezone.now()).exclude(up_to_date()).count()
    )


@contextmanager
def bounded_transaction():
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '1000ms'")
                cursor.execute("SET LOCAL statement_timeout = '5000ms'")
        yield


def error_code(exc):
    """Stable code stored on the run; never exception text, SQL or payload values."""
    if isinstance(exc, ContractViolation) and SAFE_CODE.match(str(exc.code)):
        return f"contract:{exc.code}"
    return "contract_violation" if isinstance(exc, ContractViolation) else "unexpected_error"


def rebuild_one(pk):
    """Rebuild one run. Returns "rebuilt", "changed" (left for a later pass) or "gone".

    A DatabaseError is transient and propagates unchanged. Any other exception is
    permanent: the run is marked failed (only if it is still unchanged) and it propagates.
    """
    seen = {"pk": pk}
    try:
        with bounded_transaction():
            run = (
                PlaytestRun.objects.filter(pk=pk, expires_at__gt=timezone.now()).select_related("round__build").first()
            )
            if run is None:
                return "gone"
            seen["last_received_at"] = run.last_received_at
            items = replay_lib.by_sequence(replay_lib.stored_items(run, LIMITS["max_sequence"]))
        adapter = descriptor(run.round.build.adapter)
        # Python replay of up to max_sequence events: no lock and no transaction held.
        outcome = replay_lib.replay(adapter.name, items, run.coverage)
        with bounded_transaction():
            list(PlaytestProject.objects.select_for_update().filter(pk=run.project_id).values_list("pk", flat=True))
            unchanged = PlaytestRun.objects.filter(
                **seen, expires_at__gt=timezone.now()
            ).exists() and PlaytestEvent.objects.filter(run_id=pk).count() == len(items)
            if not unchanged:
                return "changed"
            replay_lib.store_replay(run, adapter, items, outcome)
        return "rebuilt"
    except DatabaseError:
        raise
    except Exception as exc:
        with bounded_transaction():
            PlaytestRun.objects.filter(**seen).update(rebuild_failed_at=timezone.now(), rebuild_error=error_code(exc))
        raise


def rebuild(*, apply=False, limit=100, time_budget=15, force=False, after=0, retry_failed=False):
    """One bounded pass over runs with pk > ``after``, in pk order.

    Runs marked failed are skipped unless ``retry_failed``. ``next_after`` is the cursor
    for the next pass of the same scan, or None when the scan is finished.
    """
    if not 1 <= limit <= 1000 or not 0 < time_budget <= 120 or after < 0:
        raise ValueError(_("limit: 1–1000; time-budget: greater than 0 and at most 120 seconds"))
    started, now = monotonic(), timezone.now()
    query = PlaytestRun.objects.filter(expires_at__gt=now)
    if not force:
        query = query.exclude(up_to_date())
    if not retry_failed:
        query = query.exclude(failed_rebuild())
    scan = query.filter(pk__gt=after)
    candidates = list(scan.order_by("pk").values_list("pk", flat=True)[:limit])
    rebuilt, changed, last_pk = 0, 0, after
    failed, marked = [], []
    for pk in candidates:
        if monotonic() - started >= time_budget:
            break
        if apply:
            try:
                outcome = rebuild_one(pk)
            except Exception as exc:
                # Each run fails alone; log the exception type only (messages may hold SQL or payload values).
                logger.warning("playtest_summary_rebuild_failed type=%s", type(exc).__name__)
                failed.append(pk)
                if not isinstance(exc, DatabaseError):
                    marked.append(pk)
            else:
                rebuilt += outcome == "rebuilt"
                changed += outcome == "changed"
        last_pk = pk
    remaining = scan.filter(pk__gt=last_pk).count()
    next_after = last_pk if remaining else None
    return {
        "mode": "apply" if apply else "dry_run",
        "selected": len(candidates),
        "rebuilt": rebuilt,
        "changed": changed,
        "failed": failed,
        "marked_failed": marked,
        "next_after": next_after,
        "remaining": remaining,
        "pending_total": pending_rebuild(now),
        "failed_total": failed_rebuilds(now),
        "complete": next_after is None and not failed and not changed,
        "duration_ms": round((monotonic() - started) * 1000),
    }
