"""Prove the shipped core and optional external adapter archives work without source-tree fallbacks."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from zipfile import ZipFile

from scripts import build_godot_sdk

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

    def test_isolated_core_starts_and_optional_external_adapter_archive_loads(self):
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

            # Package a standalone external adapter archive and extract it into the isolated core.
            staging = Path(folder) / "staging"
            pkg_dir = staging / "ext_adapter"
            pkg_dir.mkdir(parents=True)
            (pkg_dir / "__init__.py").write_text("")
            (pkg_dir / "game.py").write_text("from apps.playtests.adapters.starter import *\n")
            shutil.copytree(ROOT / "contracts/playtests/starter", staging / "contracts/playtests/starter")
            (pkg_dir / "registry.json").write_text(
                json.dumps(
                    {
                        "envelope_version": "1.0",
                        "adapters": {
                            "starter-1": {
                                "label": "Starter 1",
                                "api_version": 1,
                                "module": "ext_adapter.game",
                                "schema": "../contracts/playtests/starter/batch.schema.json",
                                "fixtures": "../contracts/playtests/starter/manifest.json",
                                "rulesets": ["starter-1"],
                                "status": "active",
                            }
                        },
                    }
                )
            )
            archive_path = Path(folder) / "ext-adapter.tar.gz"
            with tarfile.open(archive_path, "w:gz") as archive:
                archive.add(pkg_dir, arcname="ext_adapter")
                archive.add(staging / "contracts/playtests/starter", arcname="contracts/playtests/starter")

            with tarfile.open(archive_path) as archive:
                archive.extractall(target, filter="data") if sys.version_info >= (3, 12) else archive.extractall(target)
            result = run_probe([str(target / "ext_adapter/registry.json")])
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), ["standard-1", "starter-1"])
