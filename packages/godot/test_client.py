"""Real Godot -> local Django receiver -> offline verifier, synthetic data only."""

from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest import skipUnless

from django.test import LiveServerTestCase, override_settings
from django.utils import timezone

from apps.playtests.configuration import client_configuration, create_build, create_game, create_round, round_label
from apps.playtests.models import PlaytestEvent, PlaytestReceipt, PlaytestRun, PlaytestTester
from playtest_lab.definitions import DEFAULT_DEFINITION
from playtest_lab.label import verify_export

GODOT = shutil.which("godot")


@skipUnless(GODOT, "Godot 4 is required for the standalone desktop client integration test.")
@override_settings(PLAYTESTS_COLLECTION_ENABLED=True, MAINTENANCE_MAX_AGE_MINUTES=0)
class GodotClientTest(LiveServerTestCase):
    host = "127.0.0.1"

    def test_receipt_export_and_opt_out(self):
        with self.settings(PUBLIC_BASE_URL=self.live_server_url), TemporaryDirectory() as temp:
            lab = create_game("Synthetic game", studio_name="Synthetic studio")
            build = create_build(lab, DEFAULT_DEFINITION, label="Godot example", source_revision="synthetic")
            round_ = create_round(
                build,
                label="Godot integration",
                question="Are all three checkpoints received?",
                closes_at=timezone.now() + timedelta(hours=1),
                collection_paused=False,
            )
            round_.open()
            config = Path(temp) / "playtest.json"
            config.write_text(json.dumps(client_configuration(round_)))
            result = subprocess.run(
                [
                    "godot",
                    "--headless",
                    "--path",
                    str(Path(__file__).parent),
                    "--script",
                    "res://tests/run.gd",
                    "--",
                    str(config),
                ],
                cwd=temp,
                env={**os.environ, "XDG_DATA_HOME": temp, "HOME": temp},
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn("GODOT PLAYTEST PASS", result.stdout)
            self.assertNotIn("ERROR:", result.stdout)
            (export_path,) = Path(temp).rglob("playtest-export-*.json")
            record = json.loads(export_path.read_text())
            report = verify_export(round_label(round_), record, round_.label_sha256)
            self.assertEqual(report["verdict"], "pass", report["findings"])
            self.assertTrue(report["complete_record"])
            batch = record["batches"][0]
            self.assertEqual(str(PlaytestReceipt.objects.get().batch_id), batch["batch_id"])
            self.assertEqual(str(PlaytestTester.objects.get().client_id), batch["tester_id"])
            self.assertEqual(str(PlaytestRun.objects.get().client_id), batch["run_id"])
            self.assertEqual(PlaytestEvent.objects.count(), 5)
