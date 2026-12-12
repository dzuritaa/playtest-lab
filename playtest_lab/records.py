"""Shared local-export shape and run deduplication; no Django dependencies."""

from typing import Any

from .definitions import closed
from .standard import validate_stream

EXPORT_SCHEMA = closed(
    {
        "format_version": {"const": 1},
        "configuration": {"type": "object"},
        "history_omitted": {"type": "integer", "minimum": 0},
        "batches": {"type": "array", "maxItems": 1024, "items": {"type": "object"}},
    }
)


def group_runs(batches):
    runs: dict[tuple[str, str, str], dict[str, tuple[str, dict[str, Any]]]] = {}
    coverage_by_run: dict[tuple[str, str], str] = {}
    for batch in batches:
        identity = (batch["tester_id"], batch["run_id"])
        if coverage_by_run.setdefault(identity, batch["coverage"]) != batch["coverage"]:
            raise ValueError("conflicting_local_coverage")
        events = runs.setdefault((batch["tester_id"], batch["run_id"], batch["coverage"]), {})
        for event in batch["events"]:
            item = (batch["session_id"], event)
            if events.setdefault(event["event_id"], item) != item:
                raise ValueError("conflicting_local_event")
    return runs


def stream_gaps(runs):
    return sum(int(validate_stream(list(events.values()), coverage)) for (_, _, coverage), events in runs.items())
