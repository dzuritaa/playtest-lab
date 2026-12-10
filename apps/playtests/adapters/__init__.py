"""Explicit, typed adapter registry. Wire values never select import paths."""

from dataclasses import dataclass
from importlib import import_module
import json
from pathlib import Path
from types import ModuleType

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
    labels: tuple[str, ...] = ("Observación", "Detalle")

    @property
    def implementation(self):
        return import_module(self.module) if isinstance(self.module, str) else self.module

    @property
    def summary_version(self):
        return self.implementation.SUMMARY_VERSION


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
