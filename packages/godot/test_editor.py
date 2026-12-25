"""Real Godot editor pairing -> local Django remote API, synthetic data only."""

from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest import skipUnless
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.test import LiveServerTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.playtests.configuration import client_configuration, create_build, create_game, create_round, set_collection
from apps.playtests.models import (
    PlaytestEvent,
    PlaytestMembership,
    PlaytestReceipt,
    PlaytestRun,
    PlaytestTester,
)
from playtest_lab.definitions import DEFAULT_DEFINITION
from scripts import build_godot_sdk

GODOT = shutil.which("godot")


@skipUnless(GODOT, "Godot 4 is required for the editor pairing integration test.")
@override_settings(
    PLAYTESTS_COLLECTION_ENABLED=True,
    MAINTENANCE_MAX_AGE_MINUTES=0,
    PLAYTESTS_OPERATOR_CONTACT="mailto:privacy@example.invalid",
)
class GodotEditorConnectionTest(LiveServerTestCase):
    host = "127.0.0.1"

    def test_editor_pairing_import_probe_and_disconnect(self):
        with self.settings(PUBLIC_BASE_URL=self.live_server_url), TemporaryDirectory() as temp:
            lab = create_game("Synthetic editor game", studio_name="Synthetic studio")
            maintainer = get_user_model().objects.create_user("editor_tester")
            lab.memberships.create(user=maintainer, role=PlaytestMembership.Role.MAINTAINER)

            self.client.force_login(maintainer)
            pair = self.client.post(reverse("playtests:pair", args=[lab.pk]), {"action": "pair"})
            secret = pair.context["secret"]
            self.assertContains(pair, "Playtest Lab")

            build = create_build(lab, DEFAULT_DEFINITION, label="Godot editor build", source_revision="synthetic")
            synthetic_round = set_collection(
                create_round(
                    build,
                    label="Synthetic check",
                    question="Does editor pairing import final config and deliver a synthetic probe?",
                    closes_at=timezone.now() + timedelta(hours=1),
                    is_test=True,
                ),
                "open",
            )
            human_round = set_collection(
                create_round(
                    build,
                    label="Human check",
                    question="Does editor pairing list human rounds and reject human probes?",
                    closes_at=timezone.now() + timedelta(hours=1),
                    is_test=False,
                ),
                "open",
            )

            target = Path(temp) / "game"
            with ZipFile(build_godot_sdk.build(Path(temp))) as archive:
                archive.extractall(target)
            probe = target / "addons/probe"
            probe.mkdir()
            shutil.copy(Path(__file__).parent / "tests/editor.gd", probe / "editor.gd")
            (probe / "plugin.cfg").write_text('[plugin]\nname="Test"\nscript="editor.gd"\n')
            (target / "project.godot").write_text(
                "config_version=5\n[editor_plugins]\n"
                'enabled=PackedStringArray("res://addons/playtest_lab/plugin.cfg", "res://addons/probe/plugin.cfg")\n'
            )
            (target / "source.json").write_text(json.dumps(client_configuration(synthetic_round)))
            result = subprocess.run(
                [
                    "godot",
                    "--headless",
                    "--editor",
                    "--path",
                    str(target),
                    "--quit-after",
                    "1200",
                    "--",
                    self.live_server_url,
                    str(lab.pk),
                    str(synthetic_round.pk),
                    str(human_round.pk),
                ],
                cwd=temp,
                env={
                    **os.environ,
                    "XDG_DATA_HOME": temp,
                    "XDG_CONFIG_HOME": temp,
                    "HOME": temp,
                    "PLAYTEST_EDITOR_TOKEN": secret,
                },
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=35,
            )

            self.assertFalse(secret in result.stdout, "Temporary editor token leaked to process output.")
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn("GODOT EDITOR PASS", result.stdout)
            self.assertNotIn("ERROR:", result.stdout)

            raw_config = (target / "playtest.json").read_text()
            self.assertFalse(secret in raw_config, "Temporary editor token leaked into imported configuration.")
            self.assertEqual(json.loads(raw_config), client_configuration(human_round))

            receipt = PlaytestReceipt.objects.get()
            run = PlaytestRun.objects.get()
            tester = PlaytestTester.objects.get()
            self.assertEqual(run.round_id, synthetic_round.pk)
            self.assertEqual(receipt.run_id, run.pk)
            self.assertEqual(receipt.project_id, lab.pk)
            self.assertEqual(receipt.accepted_events, 5)
            self.assertEqual(tester.round_id, synthetic_round.pk)
            self.assertEqual(tester.client_id, synthetic_round.pk)
            self.assertFalse(run.has_gaps)

            events = list(PlaytestEvent.objects.filter(run=run).order_by("sequence"))
            self.assertEqual([event.sequence for event in events], [1, 2, 3, 4, 5])
            self.assertEqual(
                [event.payload["data"]["name"] for event in events if event.payload["type"] == "checkpoint"],
                DEFAULT_DEFINITION["checkpoints"],
            )

            self.assertFalse(PlaytestRun.objects.filter(round=human_round).exists())
            self.assertFalse(PlaytestReceipt.objects.filter(run__round=human_round).exists())
            self.assertFalse(PlaytestTester.objects.filter(round=human_round).exists())
