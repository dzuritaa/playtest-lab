"""Executable ping adapter template; copy with contracts/playtests/starter/."""

from ..contract_limits import CLOCK_PARTS, LIMITS, compact
from ..errors import ContractViolation
from .state import StreamFold

SUMMARY_VERSION = "starter-1:1"


def validate_batch(value):
    ids, sequence = set(), 0
    previous = None
    for event in value["events"]:
        if len(compact(event)) > LIMITS["max_event_bytes"]:
            raise ContractViolation("event_too_large", "too_large")
        if event["event_id"] in ids or event["sequence"] <= sequence:
            raise ContractViolation("duplicate_or_unordered_event")
        if event["clock"]["elapsed_ms"] != sum(event["clock"][part] for part in CLOCK_PARTS):
            raise ContractViolation("clock_partition_mismatch")
        if previous and any(event["clock"][key] < previous[key] for key in event["clock"]):
            raise ContractViolation("clock_reversal")
        ids.add(event["event_id"])
        sequence, previous = event["sequence"], event["clock"]


class StreamValidator(StreamFold):
    def __init__(self, coverage):
        super().__init__(coverage)
        self.previous = {}

    def feed(self, items):
        for session_id, event in items:
            if event["sequence"] <= self.last_sequence:
                raise ContractViolation("content_conflict", "conflict")
            previous = self.previous.get(session_id)
            if previous and any(event["clock"][key] < previous[key] for key in event["clock"]):
                raise ContractViolation("clock_reversal", "conflict")
            self.previous[session_id] = event["clock"]
            super().feed([(session_id, event)])


def validate_stream(items, coverage):
    validator = StreamValidator(coverage)
    validator.feed(sorted(items, key=lambda item: item[1]["sequence"]))
    return validator.incomplete()


class RunSummary:
    def __init__(self, coverage):
        self.coverage, self.count = coverage, 0

    def add(self, session_id, event):
        self.count += 1

    def result(self):
        return {"events": self.count, "coverage": self.coverage}


def summarize_cohort(reports):
    return {"runs": len(reports), "testers": len({report["tester_id"] for report in reports})}
