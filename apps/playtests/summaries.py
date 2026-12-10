"""Disposable derived summaries.

Rebuilds hold the project row FOR UPDATE, which excludes ingestion's FOR SHARE on the
same row, so a rebuilt summary can never be overwritten by a batch computed before it.
"""

from time import monotonic

from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from .adapters import ADAPTERS, descriptor, get_adapter
from .contract_limits import LIMITS
from .errors import ContractViolation
from .ingestion import replay, save_state, stored_items
from .models import PlaytestProject, PlaytestRun, PlaytestRunState
from .reporting import summarize_for


def current(run):
    return bool(run.summary and run.summary_version == get_adapter(run.round.build.adapter).SUMMARY_VERSION)


def observed_summary(run):
    if current(run):
        return dict(run.summary)
    # Missing/stale derived data is rebuilt by the bounded maintenance command.
    # Return an explicitly unavailable neutral summary; never scan events on GET.
    report = summarize_for(run.round.build.adapter, (), run.coverage)
    report["summary_unavailable"] = True
    return report


def rebuild(*, apply=False, limit=100, time_budget=15, force=False, after=0):
    if not 1 <= limit <= 1000 or not 0 < time_budget <= 120 or after < 0:
        raise ValueError(_("limit: 1–1000; time-budget: greater than 0 and at most 120 seconds"))
    started, now = monotonic(), timezone.now()
    valid = Q()
    for name in ADAPTERS:
        valid |= Q(round__build__adapter=name, summary_version=get_adapter(name).SUMMARY_VERSION) & ~Q(summary={})
    query = PlaytestRun.objects.filter(expires_at__gt=now, pk__gt=after)
    if not force:
        query = query.exclude(valid)
    candidates = list(query.order_by("pk").values_list("project_id", "pk")[:limit])
    rebuilt, last_pk = 0, after
    failed = []
    for project_id, pk in candidates:
        if monotonic() - started >= time_budget:
            break
        if not apply:
            continue
        try:
            with transaction.atomic():
                if connection.vendor == "postgresql":
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '1000ms'")
                        cursor.execute("SET LOCAL statement_timeout = '5000ms'")
                PlaytestProject.objects.select_for_update().get(pk=project_id)
                run = (
                    PlaytestRun.objects.filter(pk=pk, expires_at__gt=timezone.now())
                    .select_related("round__build")
                    .first()
                )
                if run is None:
                    continue
                adapter = descriptor(run.round.build.adapter)
                items = stored_items(run, LIMITS["max_sequence"])
                has_gaps, summary, state = replay(adapter.name, items, run.coverage)
                PlaytestRun.objects.filter(pk=pk).update(
                    summary=summary, summary_version=adapter.summary_version, has_gaps=has_gaps
                )
                if state is not None:
                    save_state(
                        run,
                        adapter,
                        state,
                        items[-1][1]["sequence"] if items else 0,
                        len(items),
                        exists=PlaytestRunState.objects.filter(run=run).exists(),
                    )
                else:
                    PlaytestRunState.objects.filter(run=run).delete()
                rebuilt += 1
        except (DatabaseError, ContractViolation):
            # Each failed run rolls back separately; no SQL/payload text in the report.
            failed.append(pk)
        last_pk = pk
    remaining = (query.filter(pk__gt=last_pk) if force and apply else query).count()
    return {
        "mode": "apply" if apply else "dry_run",
        "selected": len(candidates),
        "rebuilt": rebuilt,
        "failed": failed,
        "next_after": last_pk,
        "remaining": remaining,
        "complete": not remaining and not failed,
        "duration_ms": round((monotonic() - started) * 1000),
    }
