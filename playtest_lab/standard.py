"""Standard-1 adapter: shared lifecycle, checkpoints and declared custom events."""

from collections import Counter
from statistics import median
from typing import Any

from apps.playtests.adapter_api import ContractViolation
from apps.playtests.adapters.starter import StreamValidator as BaseStreamValidator
from apps.playtests.adapters.starter import validate_batch as validate_batch

SUMMARY_VERSION = "standard-1:1"


class StreamValidator(BaseStreamValidator):
    def __init__(self, coverage):
        super().__init__(coverage)
        self.started = False
        self.finished = False
        self.names = set()

    def feed(self, items):
        for session, event in items:
            kind = event["type"]
            if self.finished:
                raise ContractViolation("event_after_finish", "conflict")
            if kind == "run_started":
                if self.started:
                    raise ContractViolation("duplicate_run_start", "conflict")
                self.started = True
            elif not self.count and event["sequence"] == 1 and self.coverage == "from_start":
                raise ContractViolation("missing_run_start", "conflict")
            self.finished = kind == "run_finished"
            if kind in ("checkpoint", "custom_event"):
                self.names.add((kind, event["data"]["name"]))
                if len(self.names) > 56:
                    raise ContractViolation("too_many_event_names", "too_large")
            super().feed([(session, event)])


def validate_stream(items, coverage):
    fold = StreamValidator(coverage)
    fold.feed(sorted(items, key=lambda item: item[1]["sequence"]))
    return fold.incomplete()


class RunSummary:
    def __init__(self, coverage):
        self.coverage = coverage
        self.events = 0
        self.started = False
        self.outcome = None
        self.counts: Counter[str] = Counter()
        self.checkpoints = {}
        self.metrics = {}
        self.clock = {}
        self.last_checkpoint = None
        self.last_sequence = 0
        self.has_gaps = False
        self.transitions = {}

    def add(self, session_id, event):
        self.events += 1
        kind, data = event["type"], event["data"]
        gap = event["sequence"] != self.last_sequence + 1 or kind == "capture_gap"
        self.has_gaps = self.has_gaps or gap
        if gap:
            self.last_checkpoint = None
        self.last_sequence = event["sequence"]
        self.clock[session_id] = event["clock"]["simulation_ms"] + event["clock"]["planning_ms"]
        if kind == "run_started":
            self.started = True
        elif kind == "run_finished":
            self.outcome = data["outcome"]
        elif kind in ("checkpoint", "custom_event"):
            name = data["name"]
            self.counts[f"{kind}:{name}"] += 1
            if kind == "checkpoint":
                now = self.clock[session_id]
                if name not in self.checkpoints:
                    self.checkpoints[name] = True
                    previous = self.last_checkpoint
                    if previous and previous[0] == session_id:
                        key = f"{previous[1]} → {name}"
                        self.transitions[key] = now - previous[2]
                    self.last_checkpoint = (session_id, name, now)
            else:
                for field, value in data["properties"].items():
                    key = f"{name}.{field}"
                    metric = self.metrics.setdefault(
                        key, {"count": 0, "sum": 0, "min": None, "max": None, "values": Counter()}
                    )
                    metric["count"] += 1
                    if isinstance(value, bool) or isinstance(value, str):
                        metric["values"][str(value).lower() if isinstance(value, bool) else value] += 1
                    else:
                        metric["sum"] += value
                        metric["min"] = value if metric["min"] is None else min(metric["min"], value)
                        metric["max"] = value if metric["max"] is None else max(metric["max"], value)

    def result(self):
        return {
            "events": self.events,
            "coverage": self.coverage,
            "started": self.started,
            "outcome": self.outcome,
            "complete": self.started
            and self.outcome is not None
            and not self.has_gaps
            and self.coverage == "from_start",
            "observed_ms": sum(self.clock.values()),
            "counts": dict(self.counts),
            "checkpoints": dict(self.checkpoints),
            "metrics": dict(self.metrics),
            "transitions": dict(self.transitions),
            "capture_gaps": int(self.has_gaps),
        }


def summarize_cohort(reports):
    counts: Counter[str] = Counter()
    occurrences: Counter[str] = Counter()
    checkpoints: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    durations: dict[str, list[float]] = {}
    metrics: dict[str, Any] = {}
    for report in reports:
        counts.update(report.get("counts", {}))
        occurrences.update(report.get("counts", {}).keys())
        checkpoints.update(report.get("checkpoints", {}).keys())
        if report.get("outcome"):
            outcomes[report["outcome"]] += 1
        for name, value in report.get("transitions", {}).items():
            durations.setdefault(name, []).append(value)
        for name, metric in report.get("metrics", {}).items():
            row = metrics.setdefault(name, {"count": 0, "sum": 0, "min": None, "max": None, "values": Counter()})
            row["count"] += metric["count"]
            row["sum"] += metric["sum"]
            row["values"].update(metric["values"])
            if metric["min"] is not None:
                row["min"] = metric["min"] if row["min"] is None else min(row["min"], metric["min"])
                row["max"] = metric["max"] if row["max"] is None else max(row["max"], metric["max"])
    finished = sum(outcomes.values())
    return {
        "runs": len(reports),
        "testers": len({r["tester_id"] for r in reports}),
        "started": sum(r.get("started", False) for r in reports),
        "finished": finished,
        "unfinished": len(reports) - finished,
        "complete_runs": sum(1 for r in reports if r.get("complete")),
        "partial_runs": sum(1 for r in reports if r.get("coverage") == "partial"),
        "runs_with_gaps": sum(1 for r in reports if r.get("capture_gaps")),
        "outcomes": [{"id": key, "count": count} for key, count in outcomes.items()],
        "event_counts": [
            {"name": name, "count": count, "runs": occurrences[name]} for name, count in sorted(counts.items())
        ],
        "checkpoints": [{"name": name, "runs": count} for name, count in sorted(checkpoints.items())],
        "transitions": [
            {"name": name, "observations": len(values), "median_ms": median(values)}
            for name, values in sorted(durations.items())
        ],
        "metrics": [
            {
                "name": name,
                **metric,
                "options": [{"value": value, "count": count} for value, count in sorted(metric["values"].items())],
            }
            for name, metric in sorted(metrics.items())
        ],
    }
