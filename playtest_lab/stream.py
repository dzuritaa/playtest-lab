"""Shared batch/stream validators and resumable per-run stream state. No Django imports."""

from collections import Counter

from .adapter_api import CLOCK_PARTS, LIMITS, ContractViolation, StreamFold, compact

# Bump when the encoding below or the core's use of it changes.
STATE_FORMAT = 1


class StateMismatch(Exception):
    """Stored state cannot be resumed; the caller falls back to a full replay."""


def encode(value):
    """Tag every container, so decoding is unambiguous for any event payload."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Counter):
        return ["c", [[encode(key), item] for key, item in value.items()]]
    if isinstance(value, dict):
        return ["d", [[encode(key), encode(item)] for key, item in value.items()]]
    if isinstance(value, list):
        return ["l", [encode(item) for item in value]]
    if isinstance(value, tuple):
        return ["t", [encode(item) for item in value]]
    if isinstance(value, (set, frozenset)):
        return ["s", [encode(item) for item in value]]
    raise TypeError(f"Unsupported stream state type: {type(value).__name__}")


def decode(value):
    if not isinstance(value, list):
        return value
    tag, items = value
    if tag == "c":
        return Counter({decode(key): item for key, item in items})
    if tag == "d":
        return {decode(key): decode(item) for key, item in items}
    if tag == "l":
        return [decode(item) for item in items]
    if tag == "t":
        return tuple(decode(item) for item in items)
    if tag == "s":
        return {decode(item) for item in items}
    raise StateMismatch(tag)


def snapshot(fold):
    return encode(vars(fold))


def restore(cls, coverage, data):
    """Rebuild a fold; a changed attribute set means stale state, never a crash."""
    fold = cls(coverage)
    try:
        values = decode(data)
    except (TypeError, ValueError) as exc:
        raise StateMismatch("undecodable") from exc
    if not isinstance(values, dict) or values.keys() != vars(fold).keys():
        raise StateMismatch("attributes")
    vars(fold).update(values)
    return fold


class RunState:
    """Validator and summary folded over one run's events in sequence order."""

    def __init__(self, stream, summary):
        self.stream = stream
        self.summary = summary

    @classmethod
    def start(cls, implementation, coverage):
        return cls(implementation.StreamValidator(coverage), implementation.RunSummary(coverage))

    @classmethod
    def resume(cls, implementation, coverage, stream, summary):
        return cls(
            restore(implementation.StreamValidator, coverage, stream),
            restore(implementation.RunSummary, coverage, summary),
        )

    def validate(self, items):
        self.stream.feed(items)

    def summarize(self, items):
        for session_id, event in items:
            self.summary.add(session_id, event)

    @property
    def has_gaps(self):
        return self.stream.incomplete()

    def result(self):
        return self.summary.result()

    def dump(self):
        return snapshot(self.stream), snapshot(self.summary)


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
