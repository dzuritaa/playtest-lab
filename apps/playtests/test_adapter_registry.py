"""External adapter installation, historical validation and adapter-owned pinning."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from .adapters import ADAPTERS, configure_registries, descriptor, load_adapters
from .checks import check_adapter_registries, validate_startup_config
from .contract import ROOT, compact, validate_bytes
from .errors import ContractViolation, IngestionError
from .ingestion import check_identity
from .models import PlaytestBuild, PlaytestRateWindow
from .origins import valid_origin
from .tests import LabFixture

REPO = ROOT.parents[1]


def offline_validator():
    spec = spec_from_file_location("contract_validator", ROOT / "validate.py")
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RetiredContractTests(SimpleTestCase):
    def test_retired_catalog_still_self_tests_and_validates_historical_fixtures(self):
        retired = {name: replace(adapter, status="retired") for name, adapter in ADAPTERS.items()}
        with patch.dict(ADAPTERS, retired):
            for adapter in retired.values():
                manifest = json.loads(adapter.fixtures_path.read_text())
                for filename in manifest["valid_batches"]:
                    raw = (adapter.fixtures_path.parent / filename).read_bytes()
                    with self.assertRaisesRegex(ValueError, "unsupported_version"):
                        validate_bytes(raw)
                    validate_bytes(raw, allow_retired=True)
            self.assertEqual(set(offline_validator().self_test()["adapters"]), set(retired))
            # The architecture proof must work after a lifecycle status change too.
            from .test_architecture import AdapterResourceTests

            AdapterResourceTests().test_every_registered_adapter_has_executable_contract_and_presentation()

    def test_adapter_start_hook_rejects_missing_ruleset_without_key_errors(self):
        for name in ADAPTERS:
            adapter = descriptor(name)
            if not hasattr(adapter.implementation, "ruleset_of"):
                self.assertIsNone(adapter.ruleset_of({"type": "run_started", "data": {}}))
                continue
            for kind in ("run_started", "capture_started"):
                with self.subTest(adapter=adapter.name, kind=kind), self.assertRaises(ContractViolation):
                    adapter.ruleset_of({"type": kind, "data": {}})


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class ExternalRegistryTests(LabFixture):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.addCleanup(lambda: sys.path.remove(str(self.root)))
        sys.path.insert(0, str(self.root))
        self.addCleanup(lambda: sys.modules.pop("external_game", None))
        self.addCleanup(lambda: configure_registries(["adapters_builtin"]))
        (self.root / "external_game.py").write_text(
            "from apps.playtests.adapters.starter import (SUMMARY_VERSION, validate_batch, validate_stream, "
            "RunSummary, summarize_cohort)\n"
            'REGISTRY_PATH = "registry.json"\n'
        )
        (self.root / "labels.py").write_text(
            'from django.utils.translation import gettext_noop\ngettext_noop("External greeting")\n'
        )
        schema = json.loads((ROOT / "starter/batch.schema.json").read_text())
        schema["$id"] = "urn:playtest-lab:external-1"
        schema["properties"]["adapter"]["const"] = "external-1"
        (self.root / "schema.json").write_text(json.dumps(schema))
        self.body = json.loads((ROOT / "starter/batch.json").read_text())
        self.body["adapter"] = "external-1"
        (self.root / "batch.json").write_bytes(compact(self.body))
        (self.root / "manifest.json").write_text('{"valid_batches": ["batch.json"]}')
        self.catalog: dict[str, Any] = {
            "envelope_version": "1.0",
            "adapters": {
                "external-1": {
                    "label": "External game",
                    "api_version": 1,
                    "module": "external_game",
                    "schema": "schema.json",
                    "fixtures": "manifest.json",
                    "rulesets": ["external-rules"],
                    "status": "active",
                }
            },
        }
        self.path = self.root / "registry.json"
        self.path.write_text(json.dumps(self.catalog))

    def test_out_of_package_registry_ingests_with_default_unpinned_ruleset(self):
        with override_settings(PLAYTESTS_ADAPTER_REGISTRIES=[str(self.path)]):
            configure_registries([str(self.path)])
            self.assertEqual(check_adapter_registries(None), [])
            adapter = descriptor("external-1")
            self.assertEqual(adapter.schema_path, self.root / "schema.json")
            self.assertIsNone(adapter.ruleset_of(self.body["events"][0]))
            # Even another game's event name has no special meaning to the core.
            self.assertIsNone(adapter.ruleset_of({"type": "run_started", "data": {}}))
            build = PlaytestBuild.objects.create(
                project=self.lab,
                label="External",
                source_revision="test",
                adapter=adapter.name,
                ruleset="external-rules",
            )
            round_ = type(self.round).objects.create(
                build=build,
                label="External",
                question="Ping?",
                collection_paused=False,
                closes_at=timezone.now() + timedelta(days=1),
            )
            round_.open()
            self.body.update(collection_id=str(round_.collection_id), round_id=str(round_.pk), build_id=str(build.pk))
            self.assertEqual(
                self.client.post(
                    "/api/playtests/v1/batches/", compact(self.body), content_type="application/json"
                ).status_code,
                201,
            )
            # The hook also pins games that have no run_started/capture_started vocabulary.
            with patch.object(adapter.implementation, "ruleset_of", return_value="incompatible", create=True):
                with self.assertRaisesMessage(IngestionError, "unsupported_version"):
                    check_identity(round_, self.body)
            self.assertEqual(set(load_adapters(["external_game"])), set(ADAPTERS))

    def test_cli_self_test_and_i18n_extract_external_resources(self):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(self.root), str(REPO)]), "PYTHONDONTWRITEBYTECODE": "1"}
        for source in (str(self.path), "external_game"):
            result = subprocess.run(
                [sys.executable, str(ROOT / "validate.py"), "--registry", source, "--self-test", "--json"],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("external-1", json.loads(result.stdout)[0]["adapters"])
            startup_env = {
                **env,
                "DJANGO_SETTINGS_MODULE": "config.settings",
                "DJANGO_DEBUG": "true",
                "PLAYTESTS_ADAPTER_REGISTRIES": json.dumps([source]),
            }
            startup = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import django; django.setup(); "
                    "from apps.playtests.adapters import descriptor; print(descriptor('external-1').name)",
                ],
                cwd=REPO,
                env=startup_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(startup.returncode, 0, startup.stdout + startup.stderr)
            self.assertEqual(startup.stdout.strip(), "external-1")
        result = subprocess.run(
            [sys.executable, str(REPO / "scripts/i18n.py"), "--registry", str(self.path), "extract"],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue({"External game", "External greeting"} <= set(json.loads(result.stdout)))

    def test_candidate_catalog_resolves_its_own_template_library(self):
        (self.root / "external_tags.py").write_text(
            "from django import template\nregister = template.Library()\n"
            "@register.filter\ndef label(value):\n    return value\n"
        )
        self.addCleanup(lambda: sys.modules.pop("external_tags", None))
        (self.root / "external_game.py").write_text(
            'from apps.playtests.adapters.starter import *\nTEMPLATE_LIBRARY = "external_tags"\n'
        )
        (self.root / "external.html").write_text("{% load adapter_tags %}{{ report|external_tags__label }}")
        self.catalog["adapters"]["external-1"]["templates"] = {"run_template": "external.html"}
        self.path.write_text(json.dumps(self.catalog))
        from django.conf import settings

        templates = deepcopy(settings.TEMPLATES)
        templates[0]["DIRS"] = [self.root, *templates[0]["DIRS"]]
        with override_settings(TEMPLATES=templates, PLAYTESTS_ADAPTER_REGISTRIES=[str(self.path)]):
            self.assertEqual(check_adapter_registries(None), [])

    def test_summary_version_collisions_across_external_modules_fail_e011(self):
        from types import ModuleType

        from .adapters import validate_adapters

        configure_registries([str(self.path)])
        original = descriptor("external-1")
        other_module = ModuleType("external_second")
        for name in ("SUMMARY_VERSION", "validate_batch", "validate_stream", "RunSummary", "summarize_cohort"):
            setattr(other_module, name, getattr(original.implementation, name))
        candidates = {**ADAPTERS, "external-2": replace(original, name="external-2", module=other_module)}
        with patch("apps.playtests.checks.load_adapters", return_value=candidates):
            errors = check_adapter_registries(None)
            self.assertEqual(errors[0].id, "playtests.E011")
            self.assertIn("shared by different adapter modules", errors[0].msg)
        # Two adapter IDs legitimately share the very same implementation module.
        shared = {"first": original, "second": replace(original, name="external-2")}
        validate_adapters(shared)

    def test_registry_declares_app_templates_and_spanish_catalog_without_settings_edits(self):
        import polib

        app = self.root / "external_assets"
        app.mkdir()
        (app / "__init__.py").write_text("")
        templates = app / "templates"
        templates.mkdir()
        (templates / "external.html").write_text('{% load i18n %}{% translate "External greeting" %}')
        locale = app / "locale/es/LC_MESSAGES"
        locale.mkdir(parents=True)
        po = polib.POFile()
        po.metadata = {"Language": "es", "Content-Type": "text/plain; charset=UTF-8"}
        po.append(polib.POEntry(msgid="External greeting", msgstr="Saludo externo"))
        po.save_as_mofile(str(locale / "django.mo"))
        self.catalog["django_app"] = "external_assets"
        self.catalog["adapters"]["external-1"]["templates"] = {"run_template": "external.html"}
        self.path.write_text(json.dumps(self.catalog))
        for source in (str(self.path), "external_game"):
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import django; django.setup(); "
                    "from django.conf import settings; "
                    "from django.template.loader import render_to_string; "
                    "from django.utils.translation import override; "
                    "from apps.playtests.checks import check_adapter_registries; "
                    "assert not check_adapter_registries(None), check_adapter_registries(None); "
                    "assert 'external_assets' in settings.INSTALLED_APPS; "
                    "context = override('es'); context.__enter__(); "
                    "assert render_to_string('external.html') == 'Saludo externo'; print('app-assets-ok')",
                ],
                cwd=REPO,
                env={
                    **os.environ,
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "DJANGO_DEBUG": "true",
                    "PYTHONPATH": os.pathsep.join([str(self.root), str(REPO)]),
                    "PLAYTESTS_ADAPTER_REGISTRIES": json.dumps([source]),
                },
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("app-assets-ok", result.stdout)
        invalid: Any
        for invalid in ("missing_external_app", [], ""):
            self.catalog["django_app"] = invalid
            self.path.write_text(json.dumps(self.catalog))
            with self.subTest(invalid=invalid), override_settings(PLAYTESTS_ADAPTER_REGISTRIES=[str(self.path)]):
                self.assertEqual(check_adapter_registries(None)[0].id, "playtests.E011")

    def test_broken_adapter_resources_fail_checks_and_startup(self):
        original = deepcopy(self.catalog)
        changes: tuple[dict[str, Any], ...] = (
            {"api_version": 99},
            {"rulesets": []},
            {"schema": "missing.json"},
            {"fixtures": "missing.json"},
            {"module": "missing_external_module"},
            {"module": "json"},
            {"templates": {"run_template": "missing.html"}},
        )
        for change in changes:
            with self.subTest(change=change):
                self.catalog = deepcopy(original)
                self.catalog["adapters"]["external-1"].update(change)
                self.path.write_text(json.dumps(self.catalog))
                with override_settings(PLAYTESTS_ADAPTER_REGISTRIES=[str(self.path)]):
                    self.assertEqual(check_adapter_registries(None)[0].id, "playtests.E011")
                    with self.assertRaisesRegex(ImproperlyConfigured, "playtests.E011"):
                        validate_startup_config()
        self.catalog = original
        self.path.write_text(json.dumps(self.catalog))
        for contents in (
            'from apps.playtests.adapters.starter import *\nTEMPLATE_LIBRARY = "missing_library"\n',
            "from apps.playtests.adapters.starter import *\nvalidate_stream = None\n",
        ):
            (self.root / "external_game.py").write_text(contents)
            sys.modules.pop("external_game", None)
            with override_settings(PLAYTESTS_ADAPTER_REGISTRIES=[str(self.path)]):
                self.assertEqual(check_adapter_registries(None)[0].id, "playtests.E011")
                with self.assertRaisesRegex(ImproperlyConfigured, "playtests.E011"):
                    validate_startup_config()
            result = subprocess.run(
                [sys.executable, str(REPO / "manage.py"), "check"],
                cwd=REPO,
                env={
                    **os.environ,
                    "DJANGO_DEBUG": "true",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "PYTHONPATH": str(self.root),
                    "PLAYTESTS_ADAPTER_REGISTRIES": json.dumps([str(self.path)]),
                },
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("playtests.E011", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        (self.root / "external_game.py").write_text("from apps.playtests.adapters.starter import *\n")
        (self.root / "schema.json").write_text('{"type": "not-a-json-schema-type"}')
        sys.modules.pop("external_game", None)
        with override_settings(PLAYTESTS_ADAPTER_REGISTRIES=[str(self.path)]):
            self.assertEqual(check_adapter_registries(None)[0].id, "playtests.E011")

    def test_duplicate_ids_fail_loading_system_check_and_startup(self):
        self.catalog["adapters"]["standard-1"] = self.catalog["adapters"].pop("external-1")
        self.path.write_text(json.dumps(self.catalog))
        with self.assertRaisesRegex(ValueError, "Duplicate adapter id"):
            load_adapters([str(self.path)])
        with override_settings(PLAYTESTS_ADAPTER_REGISTRIES=[str(self.path)]):
            self.assertEqual(check_adapter_registries(None)[0].id, "playtests.E011")
            with self.assertRaisesRegex(ImproperlyConfigured, "Duplicate adapter id"):
                validate_startup_config()
        result = subprocess.run(
            [sys.executable, str(REPO / "manage.py"), "check"],
            cwd=REPO,
            env={
                **os.environ,
                "DJANGO_DEBUG": "true",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PLAYTESTS_ADAPTER_REGISTRIES": json.dumps([str(self.path)]),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("playtests.E011", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        # JSON duplicate keys cannot silently replace an earlier adapter either.
        entry = json.dumps(self.catalog["adapters"]["standard-1"])
        self.path.write_text(
            '{"envelope_version":"1.0","adapters":{"external-1":' + entry + ',"external-1":' + entry + "}}"
        )
        with self.assertRaisesRegex(ValueError, "Duplicate registry key"):
            load_adapters([str(self.path)])


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class MalformedStartHTTPTests(LabFixture):
    def test_malformed_first_events_are_422_before_rate_admission(self):
        for name in ADAPTERS:
            adapter = descriptor(name)
            folder = adapter.fixtures_path.parent
            manifest = json.loads(adapter.fixtures_path.read_text())
            filenames = [name for name in manifest["invalid_batches"] if name.startswith("missing-start-")]
            self.assertEqual(len(filenames), 3, adapter.name)
            for filename in filenames:
                with self.subTest(adapter=adapter.name, fixture=filename):
                    raw = (folder / filename).read_bytes()
                    response = self.client.post("/api/playtests/v1/batches/", raw, content_type="application/json")
                    self.assertEqual((response.status_code, response.json()["error"]), (422, "schema_invalid"))
                    body = json.loads(raw)
                    malformed_events: tuple[Any, ...] = (None, [], 1, {}, {"type": "run_started", "data": None})
                    for malformed in malformed_events:
                        body["events"][0] = deepcopy(malformed)
                        response = self.client.post(
                            "/api/playtests/v1/batches/", compact(body), content_type="application/json"
                        )
                        self.assertEqual(response.status_code, 422)
        self.assertFalse(PlaytestRateWindow.objects.exists())

    def test_round_clean_and_deployment_share_canonical_origin_rules(self):
        for origin in (
            "HTTPS://game.example",
            " https://game.example",
            "https://game.example\n",
            "https://*.example",
            "https://game.example/",
            "https://game.example:99999",
            "https://user@game.example",
            "https://game.example/path",
        ):
            with self.subTest(origin=origin):
                self.assertFalse(valid_origin(origin))
                self.round.browser_origin = origin
                with self.assertRaises(ValidationError):
                    self.round.clean()
        for origin in ("https://game.example", "https://game.example:443", "https://[::1]:8443"):
            self.assertTrue(valid_origin(origin))
