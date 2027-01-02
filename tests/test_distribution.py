"""Prove the shipped core and optional archives work without source-tree fallbacks."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts import build_godot_sdk, build_reference_packages

ROOT = Path(__file__).resolve().parents[1]


class DistributionTests(unittest.TestCase):
    def test_godot_sdk_installs_without_sample_or_round_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)
            with ZipFile(build_godot_sdk.build(target)) as archive:
                self.assertCountEqual(
                    archive.namelist(),
                    [
                        f"addons/playtest_lab/{name}"
                        for name in (
                            "playtest_client.gd",
                            "protocol.gd",
                            "autoload.gd",
                            "autoload.gd.uid",
                            "plugin.cfg",
                            "plugin.gd",
                            "editor_connection.gd",
                            "consent.tscn",
                            "consent.gd",
                            "trigger.gd",
                            "checkpoint.gd",
                            "finish.gd",
                            "README.md",
                            "LICENSE",
                        )
                    ],
                )
                archive.extractall(target)
            if shutil.which("godot"):
                (target / "project.godot").write_text("config_version=5\n")
                (target / "check.gd").write_text(
                    """extends SceneTree
const Client := preload("res://addons/playtest_lab/playtest_client.gd")
func _initialize() -> void:
    var client := Client.new()
    root.add_child(client)
    assert(not client.load_configuration() and not client.is_sharing())
    print("SDK READY")
    quit()
"""
                )
                result = subprocess.run(
                    ["godot", "--headless", "--path", folder, "--script", "res://check.gd"],
                    env={**os.environ, "HOME": folder, "XDG_DATA_HOME": folder},
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("SDK READY", result.stdout, result.stderr)

    def test_isolated_core_starts_and_optional_packages_restore_historical_contracts(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)
            for name in ("apps", "config", "playtest_lab", "templates", "static", "locale"):
                shutil.copytree(ROOT / name, target / name, ignore=shutil.ignore_patterns("__pycache__"))
            core = target / "contracts/playtests"
            core.mkdir(parents=True)
            shutil.copy(ROOT / "contracts/playtests/registry.json", core / "registry.json")
            shutil.copytree(ROOT / "contracts/playtests/standard-1", core / "standard-1")
            (core / "v1").mkdir()
            for name in ("envelope.schema.json", "limits.json"):
                shutil.copy(ROOT / "contracts/playtests/v1" / name, core / "v1" / name)
            probe = """import sys, json; sys.path.insert(0, sys.argv[1]); import django; django.setup()
from apps.playtests.adapters import ADAPTERS
from apps.playtests.checks import validate_startup_config
from apps.playtests.contract import validate_bytes
validate_startup_config()
for adapter in ADAPTERS.values():
    manifest = json.loads(adapter.fixtures_path.read_text())
    for filename in manifest['valid_batches']:
        validate_bytes((adapter.fixtures_path.parent / filename).read_bytes(), allow_retired=True)
if "awakening-8" in ADAPTERS and "laneheroes-1" not in ADAPTERS:
    from contextlib import redirect_stdout
    from django.core.management import call_command
    with redirect_stdout(sys.stderr):
        call_command("test", "apps.playtests.test_awakening8", verbosity=0, interactive=False)
print(json.dumps(sorted(ADAPTERS)))
"""
            env = {
                **os.environ,
                "DJANGO_SETTINGS_MODULE": "config.settings",
                "DJANGO_DEBUG": "true",
                "DJANGO_ENV": "production",
                "PLAYTESTS_ADAPTER_REGISTRIES": "",
                "DATABASE_URL": "sqlite:///" + str(target / "test.sqlite3"),
            }

            def run_probe(registries):
                return subprocess.run(
                    [sys.executable, "-I", "-c", probe, str(target)],
                    cwd=target,
                    env={**env, "PLAYTESTS_ADAPTER_REGISTRIES": json.dumps(registries)},
                    capture_output=True,
                    text=True,
                    timeout=30,
                )

            result = run_probe([])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), ["standard-1"])
            with patch.object(build_reference_packages, "ROOT", target):
                shutil.copytree(
                    ROOT / "adapters_builtin", target / "adapters_builtin", ignore=shutil.ignore_patterns("__pycache__")
                )
                for path in (ROOT / "contracts/playtests").glob("awakening-*"):
                    shutil.copytree(path, core / path.name)
                shutil.copytree(ROOT / "contracts/playtests/laneheroes-1", core / "laneheroes-1")
                shutil.copytree(ROOT / "contracts/playtests/v1/fixtures", core / "v1/fixtures")
                shutil.copy(ROOT / "contracts/playtests/v1/batch.schema.json", core / "v1/batch.schema.json")
                build_reference_packages.main()
            shutil.rmtree(target / "adapters_builtin")
            for path in [*core.glob("awakening-*"), core / "laneheroes-1", core / "v1/fixtures"]:
                shutil.rmtree(path)
            (core / "v1/batch.schema.json").unlink()
            registries = []
            for game in ("awakening", "laneheroes"):
                with tarfile.open(target / f"dist/playtest-{game}-adapters.tar.gz") as archive:
                    archive.extractall(target, filter="data") if sys.version_info >= (3, 12) else archive.extractall(
                        target
                    )
                registries.append(str(target / f"adapters_builtin/{game}.registry.json"))
                result = run_probe(registries)
                self.assertEqual(result.returncode, 0, result.stderr)
                if game == "awakening":
                    installed = json.loads(result.stdout)
                    self.assertIn("awakening-7", installed)
                    self.assertIn("awakening-8", installed)
                    self.assertIn("awakening-9", installed)
                    self.assertNotIn("laneheroes-1", installed)
            references = json.loads((ROOT / "adapters_builtin/registry.json").read_text())["adapters"]
            self.assertEqual(json.loads(result.stdout), sorted(["standard-1", *references]))
