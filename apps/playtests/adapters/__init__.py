"""Explicit, typed adapter registry with Django app/template validation."""

import json
from pathlib import Path

from playtest_lab.registry import ADAPTERS as ADAPTERS
from playtest_lab.registry import CATALOG as CATALOG
from playtest_lab.registry import LEGACY_DEFAULT as LEGACY_DEFAULT
from playtest_lab.registry import ROOT as ROOT
from playtest_lab.registry import Adapter as Adapter
from playtest_lab.registry import FilterField as FilterField
from playtest_lab.registry import configure_registries as configure_registries
from playtest_lab.registry import descriptor as descriptor
from playtest_lab.registry import get_adapter as get_adapter
from playtest_lab.registry import legacy_default as legacy_default
from playtest_lab.registry import load_adapters as load_adapters
from playtest_lab.registry import registry_documents as registry_documents
from playtest_lab.registry import registry_keys as registry_keys


def configured_registries():
    # The standalone validator only depends on jsonschema, not Django.
    try:
        from django.conf import settings
    except ImportError:
        return []
    return getattr(settings, "PLAYTESTS_ADAPTER_REGISTRIES", []) if settings.configured else []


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


def validate_adapters(adapters):
    """Eagerly check trusted adapter resources before accepting any HTTP traffic."""
    from django.template import Engine

    from playtest_lab.adapter_api import ADAPTER_API_VERSION, AdapterModule
    from playtest_lab.contract import validator_for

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
