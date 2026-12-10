"""Explicit, typed adapter registry. Wire values never select import paths."""

from dataclasses import dataclass
from importlib import import_module
import json
from pathlib import Path
from types import ModuleType

from .state import STATE_FORMAT, RunState

ROOT = Path(__file__).resolve().parents[3] / "contracts/playtests"
CATALOG = json.loads((ROOT / "registry.json").read_text())
LEGACY_DEFAULT = CATALOG["legacy_default"]


@dataclass(frozen=True)
class FilterField:
    name: str
    label: str
    choices: tuple[tuple[str, str], ...]
    summary_key: str


@dataclass(frozen=True)
class Adapter:
    name: str
    label: str
    module: str | ModuleType
    schema_path: Path
    fixtures_path: Path
    rulesets: tuple[str, ...]
    status: str = "active"
    cohort_template: str = "playtests/adapters/generic/cohort.html"
    run_template: str = "playtests/adapters/generic/run.html"
    timeline_template: str = "playtests/adapters/generic/event.html"
    row_template: str = "playtests/adapters/generic/row.html"
    run_heading_template: str = "playtests/adapters/generic/heading.html"
    filter_fields: tuple[FilterField, ...] = ()
    labels: tuple[str, ...] = ("Observation", "Detail")

    def __post_init__(self):
        if self.status not in {"active", "deprecated", "retired"}:
            raise ValueError(f"Invalid adapter status: {self.status!r}")

    @property
    def implementation(self):
        return import_module(self.module) if isinstance(self.module, str) else self.module

    @property
    def summary_version(self):
        return self.implementation.SUMMARY_VERSION

    @property
    def template_library(self) -> str | None:
        """Dotted path of a ``template.Library`` module with this game's review filters.

        Declared as ``TEMPLATE_LIBRARY`` in the adapter module; ``{% load adapter_tags %}``
        exposes the filters of every registered adapter's library.
        """
        return getattr(self.implementation, "TEMPLATE_LIBRARY", None)

    @property
    def state_version(self) -> str | None:
        """Version of resumable stream state, or None when only full replay is supported.

        Incremental support is optional: a module with ``StreamValidator`` (see
        ``state.StreamFold``) and an incremental ``RunSummary`` opts in. Bump the
        module's ``STATE_VERSION`` when either fold changes its attributes or meaning.
        """
        implementation = self.implementation
        if getattr(implementation, "StreamValidator", None) is None:
            return None
        state = getattr(implementation, "STATE_VERSION", 1)
        return f"{STATE_FORMAT}:{self.name}:{state}:{implementation.SUMMARY_VERSION}"

    def start_state(self, coverage) -> RunState:
        return RunState.start(self.implementation, coverage)

    def resume_state(self, coverage, stream, summary) -> RunState:
        """Raise ``state.StateMismatch`` when the stored folds cannot be resumed."""
        return RunState.resume(self.implementation, coverage, stream, summary)


ADAPTERS: dict[str, Adapter] = {}
for name, entry in CATALOG["adapters"].items():
    ADAPTERS[name] = Adapter(
        name=name,
        label=entry["label"],
        module=entry["module"],
        schema_path=ROOT / entry["schema"],
        fixtures_path=ROOT / entry["fixtures"],
        rulesets=tuple(entry["rulesets"]),
        status=entry["status"],
        **entry["templates"],
        filter_fields=tuple(
            FilterField(**{**field, "choices": tuple(tuple(choice) for choice in field["choices"])})
            for field in entry["filters"]
        ),
        labels=tuple(entry["labels"]),
    )


def descriptor(name):
    if not isinstance(name, str) or name not in ADAPTERS:
        raise ValueError("unsupported_version")
    return ADAPTERS[name]


def get_adapter(name):
    return descriptor(name).implementation
