"""Resumable per-run stream state: a validator fold and a summary fold, stored as JSON.

An adapter opts into incremental ingestion by exposing ``StreamValidator``: a class
whose ``feed(items)`` checks events in ascending sequence order that all follow the
events already fed, and whose ``incomplete()`` returns the stream's ``has_gaps``.
Its ``RunSummary`` already folds events one at a time. Both objects keep their
state in plain attributes (dict, list, set, tuple, Counter and JSON scalars), so
the core can persist them between batches without adapter-specific code.

Adapters without ``StreamValidator`` keep the full-replay default
(``validate_stream`` plus ``RunSummary`` over every stored event).
"""

from collections import Counter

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


class StreamFold:
    """Shared bookkeeping for stream validators: has_gaps over everything fed."""

    def __init__(self, coverage):
        self.coverage = coverage
        self.count = 0
        self.last_sequence = 0
        self.capture_gap = False

    def feed(self, items):
        for _, event in items:
            self.count += 1
            self.last_sequence = event["sequence"]
            self.capture_gap = self.capture_gap or event["type"] == "capture_gap"

    def incomplete(self):
        return bool(self.count and (self.count != self.last_sequence or self.capture_gap))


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
