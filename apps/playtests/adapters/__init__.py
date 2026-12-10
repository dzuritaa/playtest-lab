"""Explicit, typed adapter registry. Wire values never select import paths."""

from dataclasses import dataclass
from importlib import import_module
import json
from pathlib import Path
from types import ModuleType

from .state import STATE_FORMAT, RunState


def registry_keys(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError(f"Duplicate registry key: {key!r}.")
        values[key] = value
    return values


ROOT = Path(__file__).resolve().parents[3] / "contracts/playtests"
CATALOG = json.loads((ROOT / "registry.json").read_text(), object_pairs_hook=registry_keys)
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


def configured_registries():
    # The standalone validator only depends on jsonschema, not Django.
    try:
        from django.conf import settings
    except ImportError:
        return []
    return getattr(settings, "PLAYTESTS_ADAPTER_REGISTRIES", []) if settings.configured else []


def registry_documents(sources):
    if not isinstance(sources, (list, tuple)) or any(not isinstance(source, str) for source in sources):
        raise ValueError("PLAYTESTS_ADAPTER_REGISTRIES must be a list of registry paths or modules.")
    yield ROOT, CATALOG
    for source in ["adapters_builtin", *sources]:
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


def registry_apps(sources):
    """Trusted registry declarations supply template apps and their locale directories."""
    from django.apps import AppConfig

    result = {}
    for _root, catalog in registry_documents(sources):
        declaration = catalog.get("django_app")
        if declaration is None:
            continue
        if not isinstance(declaration, str) or not declaration:
            raise ValueError("Registry django_app must name a Django app or AppConfig.")
        config = AppConfig.create(declaration)
        result[config.name] = (declaration, Path(config.path) / "locale")
    return result


def validate_registry_apps(sources):
    from django.apps import apps
    from django.conf import settings

    if getattr(settings, "_ADAPTER_ASSET_ERROR", None):
        raise ValueError(settings._ADAPTER_ASSET_ERROR)
    for name, (_declaration, locale) in registry_apps(sources).items():
        if not apps.is_installed(name):
            raise ValueError(f"Registry Django app {name!r} is not installed; restart with its registry configured.")
        if locale.is_dir() and locale not in [Path(path) for path in settings.LOCALE_PATHS]:
            raise ValueError(f"Registry locale directory for {name!r} is not configured.")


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


# Keep Django importable so manage.py check can report playtests.E011 instead of
# an import traceback. WSGI calls validate_startup_config before serving requests.
ADAPTERS = load_adapters([])
try:
    ADAPTERS.update(load_adapters(configured_registries()))
except Exception:  # The system check reports broken trusted registry modules as E011.
    pass


def configure_registries(sources):
    """Load trusted operator-supplied resources atomically (also used by offline tools)."""
    adapters = load_adapters(sources)
    ADAPTERS.clear()
    ADAPTERS.update(adapters)


def descriptor(name):
    if not isinstance(name, str) or name not in ADAPTERS:
        raise ValueError("unsupported_version")
    return ADAPTERS[name]


def get_adapter(name):
    return descriptor(name).implementation


def validate_adapters(adapters):
    """Eagerly check trusted adapter resources before accepting any HTTP traffic."""
    from django.template import Engine

    from ..adapter_api import ADAPTER_API_VERSION, AdapterModule
    from ..contract import validator_for
    from ..templatetags.adapter_tags import combined

    validator_for.cache_clear()
    libraries = []
    versions: dict[str, AdapterModule] = {}
    for adapter in adapters.values():
        if type(adapter.api_version) is not int or adapter.api_version != ADAPTER_API_VERSION:
            raise ValueError(f"Adapter {adapter.name!r} targets an unsupported adapter API version.")
        implementation = adapter.implementation
        if not isinstance(implementation, AdapterModule) or not isinstance(implementation.SUMMARY_VERSION, str):
            raise ValueError(f"Adapter {adapter.name!r} does not implement AdapterModule.")
        for name in ("validate_batch", "validate_stream", "RunSummary", "summarize_cohort"):
            if not callable(getattr(implementation, name)):
                raise ValueError(f"Adapter {adapter.name!r} has invalid {name}.")
        if (
            not implementation.SUMMARY_VERSION
            or not adapter.rulesets
            or any(not isinstance(rule, str) or not rule for rule in adapter.rulesets)
        ):
            raise ValueError(f"Adapter {adapter.name!r} needs a summary version and non-empty rulesets.")
        owner = versions.setdefault(implementation.SUMMARY_VERSION, implementation)
        if owner is not implementation:
            raise ValueError(
                f"SUMMARY_VERSION {implementation.SUMMARY_VERSION!r} is shared by different adapter modules."
            )
        summary = implementation.RunSummary("partial")
        if not callable(getattr(summary, "add", None)) or not callable(getattr(summary, "result", None)):
            raise ValueError(f"Adapter {adapter.name!r} has an invalid summary fold.")
        for hook in ("ruleset_of", "StreamValidator"):
            if hasattr(implementation, hook) and not callable(getattr(implementation, hook)):
                raise ValueError(f"Adapter {adapter.name!r} has invalid {hook}.")
        if hasattr(implementation, "StreamValidator"):
            stream = implementation.StreamValidator("partial")
            if not callable(getattr(stream, "feed", None)) or not callable(getattr(stream, "incomplete", None)):
                raise ValueError(f"Adapter {adapter.name!r} has an invalid stream fold.")
        validator_for(adapter.schema_path)
        manifest = json.loads(adapter.fixtures_path.read_text(), object_pairs_hook=registry_keys)
        if not isinstance(manifest, dict) or not (manifest.get("valid_batches") or manifest.get("valid_streams")):
            raise ValueError(f"Adapter {adapter.name!r} needs an executable fixture manifest.")
        if adapter.template_library:
            libraries.append(adapter.template_library)
    library = combined(libraries)
    base = Engine.get_default()
    # Check the candidate catalog rather than whichever registry was imported
    # earlier. A separate engine also avoids cached templates hiding a bad edit.
    engine = Engine(dirs=base.dirs, loaders=base.loaders, libraries=base.libraries, builtins=base.builtins)
    engine.template_libraries["adapter_tags"] = library
    for adapter in adapters.values():
        for name in ("cohort_template", "run_template", "timeline_template", "row_template", "run_heading_template"):
            engine.get_template(getattr(adapter, name))
