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
    def test_core_holds_no_game_library_and_registered_libraries_are_namespaced(self):
        core = Path(__file__).resolve().parent / "templatetags"
        self.assertEqual(
            sorted(path.name for path in core.glob("*.py")), ["__init__.py", "adapter_tags.py", "playtest_tags.py"]
        )
        self.assertEqual(ADAPTERS["standard-1"].template_library, None)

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
        self.batch = self.validator.validate_file(VALIDATOR.parent / "standard-1/batch.json")

    def test_missing_sequences_or_changed_retries_fail_the_self_test(self):
        adapter = ADAPTERS["standard-1"]
        self.assertEqual(self.validator.check_stream(adapter, "ordered_stream", [self.batch, self.batch]), 1)
        gapped = {**self.batch, "events": self.batch["events"][:1] + self.batch["events"][2:]}
        with self.assertRaisesMessage(AssertionError, "has_gaps=True, capture_gap=False"):
            self.validator.check_stream(adapter, "synthetic_stream", [gapped])
        changed = {**self.batch, "events": [{**self.batch["events"][1], "data": {"name": "movement"}}]}
        with self.assertRaisesMessage(AssertionError, "changed between batches"):
            self.validator.check_stream(adapter, "engine_stream", [self.batch, changed])
