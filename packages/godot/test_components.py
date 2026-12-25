"""Real Godot scene components -> local Django receiver, synthetic data only."""

from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest import skipUnless
from zipfile import ZipFile

from django.test import LiveServerTestCase, override_settings
from django.utils import timezone

from apps.playtests.configuration import client_configuration, create_build, create_game, create_round, set_collection
from apps.playtests.models import PlaytestEvent, PlaytestReceipt, PlaytestRun, PlaytestTester
from playtest_lab.definitions import DEFAULT_DEFINITION
from scripts import build_godot_sdk

GODOT = shutil.which("godot")


@skipUnless(GODOT, "Godot 4 is required for the component integration test.")
@override_settings(PLAYTESTS_COLLECTION_ENABLED=True, MAINTENANCE_MAX_AGE_MINUTES=0)
class GodotComponentsTest(LiveServerTestCase):
    host = "127.0.0.1"

    def test_components_flow_without_gameplay_code(self):
        with self.settings(PUBLIC_BASE_URL=self.live_server_url), TemporaryDirectory() as temp:
            lab = create_game("Synthetic components game", studio_name="Synthetic studio")
            build = create_build(lab, DEFAULT_DEFINITION, label="Godot components", source_revision="synthetic")
            round_ = set_collection(
                create_round(
                    build,
                    label="Components integration",
                    question="Do the scene components record and upload one run without gameplay code?",
                    closes_at=timezone.now() + timedelta(hours=1),
                    is_test=True,
                ),
                "open",
            )

            target = Path(temp) / "game"
            with ZipFile(build_godot_sdk.build(Path(temp))) as archive:
                archive.extractall(target)
            (target / "playtest.json").write_text(json.dumps(client_configuration(round_)))
            (target / "project.godot").write_text(
                'config_version=5\n\n[autoload]\nPlaytestLab="*res://addons/playtest_lab/autoload.gd"\n'
            )
            shutil.copy(Path(__file__).parent / "components.tscn", target)
            tests_dir = target / "tests"
            tests_dir.mkdir()
            shutil.copy(Path(__file__).parent / "tests/components.gd", tests_dir / "components.gd")

            result = subprocess.run(
                [
                    "godot",
                    "--headless",
                    "--path",
                    str(target),
                    "--script",
                    "res://tests/components.gd",
                ],
                cwd=temp,
                env={**os.environ, "XDG_DATA_HOME": temp, "XDG_CONFIG_HOME": temp, "HOME": temp},
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=25,
            )

            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn("GODOT COMPONENTS PASS", result.stdout)
            self.assertNotIn("ERROR:", result.stdout)

            receipt = PlaytestReceipt.objects.get()
            run = PlaytestRun.objects.get()
            tester = PlaytestTester.objects.get()
            self.assertEqual(run.round_id, round_.pk)
            self.assertEqual(receipt.run_id, run.pk)
            self.assertEqual(receipt.project_id, lab.pk)
            self.assertEqual(receipt.accepted_events, 5)
            self.assertEqual(tester.round_id, round_.pk)
            self.assertFalse(run.has_gaps)

            events = list(PlaytestEvent.objects.filter(run=run).order_by("sequence"))
            self.assertEqual([event.sequence for event in events], [1, 2, 3, 4, 5])
            self.assertEqual(
                [(event.payload["type"], event.payload["data"]) for event in events],
                [
                    ("run_started", {}),
                    ("checkpoint", {"name": "intro"}),
                    ("checkpoint", {"name": "movement"}),
                    ("checkpoint", {"name": "finish"}),
                    ("run_finished", {"outcome": "completed"}),
                ],
            )
