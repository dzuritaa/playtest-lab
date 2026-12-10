"""Adapter-owned review filters and the manifest-driven offline stream checks."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import ModuleType
from unittest.mock import patch

from django import template
from django.test import SimpleTestCase

from .adapters import ADAPTERS
from .templatetags.adapter_tags import combined, register

VALIDATOR = Path(__file__).resolve().parents[2] / "contracts/playtests/validate.py"


class AdapterTemplateLibraryTests(SimpleTestCase):
    def test_registered_adapters_contribute_their_filters_and_core_holds_no_game_library(self):
        self.assertIn("apps__playtests__adapters__laneheroes_tags__lane_event_label", register.filters)
        self.assertIn("apps__playtests__adapters__awakening_tags__event_title", register.filters)
        core = Path(__file__).resolve().parent / "templatetags"
        self.assertEqual(
            sorted(path.name for path in core.glob("*.py")), ["__init__.py", "adapter_tags.py", "playtest_tags.py"]
        )
        for version in range(2, 7):
            self.assertEqual(
                ADAPTERS[f"awakening-{version}"].template_library, ADAPTERS["awakening-1"].template_library
            )

    def test_same_local_filter_names_are_namespaced_by_library(self):
        modules = {}
        for name in ("game_one_tags", "game_two_tags"):
            module = ModuleType(name)
            library = template.Library()
            library.filter("label", lambda value: value)
            setattr(module, "register", library)
            modules[name] = module
        with patch.dict(sys.modules, modules):
            combined_library = combined(modules)
        self.assertEqual(set(combined_library.filters), {"game_one_tags__label", "game_two_tags__label"})
        self.assertNotIn("label", register.filters)


class ManifestStreamTests(SimpleTestCase):
    def setUp(self):
        spec = spec_from_file_location("playtest_contract_validator", VALIDATOR)
        assert spec is not None and spec.loader is not None
        self.validator = module_from_spec(spec)
        spec.loader.exec_module(self.validator)
        envelope = self.validator.validate_file(VALIDATOR.parent / "v1/fixtures/new-run.json")
        self.batch = envelope

    def test_missing_sequences_or_changed_retries_fail_the_self_test(self):
        adapter = ADAPTERS["awakening-1"]
        self.assertEqual(self.validator.check_stream(adapter, "ordered_stream", [self.batch, self.batch]), 1)
        gapped = {**self.batch, "events": self.batch["events"][:1] + self.batch["events"][2:]}
        with self.assertRaisesMessage(AssertionError, "has_gaps=True, capture_gap=False"):
            self.validator.check_stream(adapter, "synthetic_stream", [gapped])
        changed = {**self.batch, "events": [{**self.batch["events"][0], "game_month": 1}]}
        with self.assertRaisesMessage(AssertionError, "changed between batches"):
            self.validator.check_stream(adapter, "engine_stream", [self.batch, changed])
