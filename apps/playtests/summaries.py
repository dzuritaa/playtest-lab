"""Disposable derived summaries.

Rebuilds hold the project row FOR UPDATE, which excludes ingestion's FOR SHARE on the
same row, so a rebuilt summary can never be overwritten by a batch computed before it.
"""

from time import monotonic

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from .adapters import ADAPTERS, get_adapter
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
    for project_id, pk in candidates:
        if monotonic() - started >= time_budget:
            break
        if not apply:
            continue
        with transaction.atomic():
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '1000ms'")
                    cursor.execute("SET LOCAL statement_timeout = '5000ms'")
            PlaytestProject.objects.select_for_update().get(pk=project_id)
            run = (
                PlaytestRun.objects.filter(pk=pk, expires_at__gt=timezone.now()).select_related("round__build").first()
            )
            if run is None:
                continue
            run.summary = summarize_for(
                run.round.build.adapter,
                run.events.order_by("sequence").values_list("session_id", "payload").iterator(chunk_size=1000),
                run.coverage,
            )
            run.summary_version = get_adapter(run.round.build.adapter).SUMMARY_VERSION
            run.save(update_fields=["summary", "summary_version"])
            # Resumable ingestion state is re-derived from events by the next batch.
            PlaytestRunState.objects.filter(run=run).delete()
            rebuilt += 1
            last_pk = pk
    remaining = (query.filter(pk__gt=last_pk) if force and apply else query).count()
    return {
        "mode": "apply" if apply else "dry_run",
        "selected": len(candidates),
        "rebuilt": rebuilt,
        "next_after": last_pk,
        "remaining": remaining,
        "complete": not remaining,
        "duration_ms": round((monotonic() - started) * 1000),
    }
