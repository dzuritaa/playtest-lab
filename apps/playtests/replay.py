"""Shared full-replay library: canonical hashing, run replay and derived-state persistence.

Used by ingestion (fallback), ``summaries.rebuild`` and ``importer``. No HTTP, rate or
budget logic lives here; callers hold the locks documented in docs/ingestion.md.
"""

import hashlib

from .adapters import descriptor
from .contract_limits import compact
from .models import PlaytestRun, PlaytestRunState
from .reporting import summarize_for

# A full replay inside an ingestion request reads at most this many stored events.
# Larger runs that need a replay (gap fill, out-of-order batch, stale or missing state,
# full-replay-only adapter) are marked stale and left to `rebuild_playtest_summaries`.
MAX_INLINE_REPLAY_EVENTS = 2000


def normalized(value):
    if isinstance(value, dict):
        return {key: normalized(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [normalized(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def canonical(value):
    return compact(normalized(value))


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def event_hash(session_id, event):
    """Content hash of one stored event; ingestion and import must agree on it."""
    return digest({"session_id": str(session_id), "event": event})


def by_sequence(items):
    return sorted(items, key=lambda item: item[1]["sequence"])


def stored_items(run, maximum):
    """Every stored event of a run as (session client id, payload): the full-replay input."""
    rows = run.events.order_by("sequence").values_list("session__client_id", "payload")[: maximum + 1]
    return [(str(session_id), payload) for session_id, payload in rows]


def replay(adapter, items, coverage):
    """Validate and summarize a whole run. Returns (has_gaps, summary, state or None)."""
    adapter = descriptor(adapter)
    items = by_sequence([(str(session_id), event) for session_id, event in items])
    if adapter.state_version is None:
        has_gaps = adapter.implementation.validate_stream(items, coverage)
        return has_gaps, summarize_for(adapter.name, items, coverage), None
    state = adapter.start_state(coverage)
    state.validate(items)
    state.summarize(items)
    return state.has_gaps, state.result(), state


def save_state(run, adapter, state, last_sequence, event_count, *, exists):
    stream, summary = state.dump()
    values = {
        "version": adapter.state_version,
        "last_sequence": last_sequence,
        "event_count": event_count,
        "stream": stream,
        "summary": summary,
    }
    if exists:
        PlaytestRunState.objects.filter(run=run).update(**values)
    else:
        PlaytestRunState.objects.create(run=run, **values)


def replay_run(run, adapter, items):
    """Replay ``items`` as the whole run and store summary, ``has_gaps`` and state.

    Raises ``ContractViolation`` before writing anything when the stream is invalid.
    """
    adapter = descriptor(adapter)
    items = by_sequence(items)
    return store_replay(run, adapter, items, replay(adapter.name, items, run.coverage))


def store_replay(run, adapter, items, outcome):
    """Persist the ``replay()`` outcome of ``items`` (sorted by sequence); no validation here.

    ``adapter`` is a descriptor. Callers hold the project lock; ``summaries.rebuild``
    replays first and locks only to store.
    """
    has_gaps, summary, state = outcome
    PlaytestRun.objects.filter(pk=run.pk).update(
        summary=summary,
        summary_version=adapter.summary_version,
        has_gaps=has_gaps,
        rebuild_failed_at=None,
        rebuild_error="",
    )
    if state is None:
        PlaytestRunState.objects.filter(run=run).delete()
    else:
        save_state(
            run,
            adapter,
            state,
            items[-1][1]["sequence"] if items else 0,
            len(items),
            exists=PlaytestRunState.objects.filter(run=run).exists(),
        )
    return has_gaps, summary


def mark_stale(run):
    """Drop derived data so review shows "summary pending rebuild" and rebuild selects the run."""
    PlaytestRun.objects.filter(pk=run.pk).update(summary={}, summary_version="")
    PlaytestRunState.objects.filter(run=run).delete()
