"""Pure, Django-free adapter registry. Wire values never select import paths."""

from dataclasses import dataclass
from importlib import import_module
import json
from pathlib import Path
from types import ModuleType

from .contract_limits import ROOT
from .stream import STATE_FORMAT, RunState


def registry_keys(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError(f"Duplicate registry key: {key!r}.")
        values[key] = value
    return values


CATALOG = json.loads((ROOT / "registry.json").read_text(), object_pairs_hook=registry_keys)
_LEGACY_DEFAULT: str = CATALOG.get("legacy_default") or ""
LEGACY_DEFAULT = _LEGACY_DEFAULT


def legacy_default() -> str:
    return _LEGACY_DEFAULT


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
    api_version: int = 1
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
        exposes namespaced filters of every registered adapter's library.
        """
        return getattr(self.implementation, "TEMPLATE_LIBRARY", None)

    def ruleset_of(self, event) -> str | None:
        """Optional pinning hook; adapters without it do not pin event rulesets."""
        hook = getattr(self.implementation, "ruleset_of", None)
        return hook(event) if hook is not None else None

    @property
    def state_version(self) -> str | None:
        """Version of resumable stream state, or None when only full replay is supported.

        Incremental support is optional: a module with ``StreamValidator`` (see
        ``stream.StreamFold``) and an incremental ``RunSummary`` opts in. Bump the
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
        """Raise ``stream.StateMismatch`` when the stored folds cannot be resumed."""
        return RunState.resume(self.implementation, coverage, stream, summary)


def registry_documents(sources):
    if not isinstance(sources, (list, tuple)) or any(not isinstance(source, str) for source in sources):
        raise ValueError("PLAYTESTS_ADAPTER_REGISTRIES must be a list of registry paths or modules.")
    yield ROOT, CATALOG
    for source in sources:
        path = Path(source)
        if not path.is_file():
            module = import_module(source)
            if not module.__file__:
                raise ValueError(f"Registry module {source!r} has no resource directory.")
            path = Path(module.__file__).resolve().parent / module.REGISTRY_PATH
        path = path.resolve()
        catalog = json.loads(path.read_text(), object_pairs_hook=registry_keys)
        if catalog.get("envelope_version") != CATALOG["envelope_version"]:
            raise ValueError(f"Unsupported registry envelope version in {path}.")
        yield path.parent, catalog


def load_adapters(sources):
    adapters: dict[str, Adapter] = {}
    for root, catalog in registry_documents(sources):
        for name, entry in catalog["adapters"].items():
            if name in adapters:
                raise ValueError(f"Duplicate adapter id: {name!r}.")
            adapters[name] = Adapter(
                name=name,
                label=entry["label"],
                module=entry["module"],
                schema_path=root / entry["schema"],
                fixtures_path=root / entry["fixtures"],
                rulesets=tuple(entry["rulesets"]),
                status=entry["status"],
                api_version=entry["api_version"],
                **entry.get("templates", {}),
                filter_fields=tuple(
                    FilterField(**{**field, "choices": tuple(tuple(choice) for choice in field["choices"])})
                    for field in entry.get("filters", [])
                ),
                labels=tuple(entry.get("labels", ("Observation", "Detail"))),
            )
    return adapters


# The offline verifier starts with standard telemetry, even when Django is installed.
# PlaytestsConfig.ready() and offline tools explicitly add their trusted registries.
ADAPTERS = load_adapters([])


def configure_registries(sources):
    """Load trusted operator-supplied resources atomically (also used by offline tools)."""
    global _LEGACY_DEFAULT
    adapters = load_adapters(sources)
    declared = []
    for _root, catalog in registry_documents(sources):
        raw = catalog.get("legacy_default")
        if raw is not None and not isinstance(raw, str):
            raise ValueError("Registry legacy_default must be a string.")
        if raw:
            declared.append(raw)
    unique = list(dict.fromkeys(declared))
    if len(unique) > 1:
        raise ValueError(f"Conflicting legacy_default declarations: {unique!r}.")
    _LEGACY_DEFAULT = unique[0] if unique else ""
    ADAPTERS.clear()
    ADAPTERS.update(adapters)


def descriptor(name):
    if not isinstance(name, str) or name not in ADAPTERS:
        raise ValueError("unsupported_version")
    return ADAPTERS[name]


def get_adapter(name):
    return descriptor(name).implementation
