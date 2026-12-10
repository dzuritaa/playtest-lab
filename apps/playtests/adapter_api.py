"""Version 1 of the public, Django-free API for trusted adapter packages.

Adapters import server helpers only from this facade. Optional incremental hooks
(StreamValidator, STATE_VERSION), ruleset_of and TEMPLATE_LIBRARY are documented
in docs/adding-an-adapter.md; the required module surface is AdapterModule.
"""

from typing import Any, Protocol, runtime_checkable

from .contract_limits import CLOCK_PARTS as CLOCK_PARTS
from .contract_limits import LIMITS as LIMITS
from .contract_limits import compact as compact
from .errors import ContractViolation as ContractViolation

ADAPTER_API_VERSION = 1


class SummaryFold(Protocol):
    def add(self, session_id: str, event: dict[str, Any]) -> None: ...
    def result(self) -> dict[str, Any]: ...


@runtime_checkable
class AdapterModule(Protocol):
    SUMMARY_VERSION: str

    def validate_batch(self, batch: dict[str, Any]) -> None: ...
    def validate_stream(self, items: list[tuple[str, dict[str, Any]]], coverage: str) -> bool: ...
    def RunSummary(self, coverage: str) -> SummaryFold: ...
    def summarize_cohort(self, reports: list[dict[str, Any]]) -> dict[str, Any]: ...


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


SAMPLE_LIMIT = 32


def record(counts, name, rows, row):
    counts[name] += 1
    if len(rows) < SAMPLE_LIMIT:
        rows.append(row)


def coverage(counts):
    return {
        name: {"received": count, "sampled": min(count, SAMPLE_LIMIT), "truncated": count > SAMPLE_LIMIT}
        for name, count in counts.items()
    }


def validate_bytes(raw, *, allow_retired=False):
    """Validate a fixture with the server contract without coupling adapter imports to the registry."""
    from .contract import validate_bytes as validate

    return validate(raw, allow_retired=allow_retired)
