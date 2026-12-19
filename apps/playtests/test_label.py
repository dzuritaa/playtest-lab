"""Published labels are the same declarations bound into the downloaded config."""

from copy import deepcopy
from datetime import timedelta
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import uuid

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from playtest_lab.label import canonical_bytes, label_sha256, verify_export

from .configuration import client_configuration, round_label, set_collection
from .models import PlaytestBuild, PlaytestRound
from .tests import ProjectFixture

ROOT = Path(__file__).resolve().parents[2]


@override_settings(
    PUBLIC_BASE_URL="https://playtests.example.invalid",
    PLAYTESTS_OPERATOR_NAME="Example School playtests",
    PLAYTESTS_OPERATOR_CONTACT=None,
)
class PublishedLabelTests(ProjectFixture):
    def setUp(self):
        self.configuration = json.loads((ROOT / "contracts/playtests/standard-1/unity-configuration.json").read_text())
        self.standard_build = PlaytestBuild.objects.create(
            project=self.lab,
            adapter="standard-1",
            ruleset="standard-1",
            label="private build label",
            source_revision="private-source-revision",
            telemetry_definition=deepcopy(self.configuration["definition"]),
        )
        self.standard_round = PlaytestRound.objects.create(
            build=self.standard_build,
            label="private round label",
            question="private-design-question",
            player_profile="private-player-profile",
            closes_at=timezone.now() + timedelta(days=2),
            is_test=True,
            comments_enabled=False,
        )
        self.page = reverse("playtests:label", args=[self.standard_round.pk])
        self.json_url = reverse("playtests:label_json", args=[self.standard_round.pk])

    def test_public_page_headers_canonical_json_and_reader_config_binding(self):
        page = self.client.get(self.page)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "What this label cannot tell you")
        self.assertContains(page, "The operator has not published a contact.")
        self.assertContains(page, "Ask the organizer for a private way")
        self.assertContains(page, 'href="#deletion"')
        self.assertContains(page, "LIMITED PASS")
        self.assertContains(page, "Comments are not stored.")
        self.assertNotContains(page, "Redaction targets email")
        self.standard_round.comments_enabled = True
        self.standard_round.save()
        with_comments = self.client.get(self.page)
        self.assertContains(with_comments, "Comments are stored.")
        self.assertContains(with_comments, "Redaction targets email")
        self.standard_round.comments_enabled = False
        self.standard_round.save()
        response = self.client.get(self.json_url)
        self.assertEqual(response.status_code, 200)
        label = response.json()
        self.assertEqual(response.content, canonical_bytes(label))
        fingerprint = hashlib.sha256(response.content).hexdigest()
        self.assertEqual(response["ETag"], f'"{fingerprint}"')
        for result in (response, page):
            self.assertEqual(result["Cache-Control"], "no-store")
            self.assertEqual(result["X-Robots-Tag"], "noindex")
            self.assertEqual(result["Referrer-Policy"], "no-referrer")
            for secret in (
                "private-design-question",
                "private-player-profile",
                "private-source-revision",
                "private build label",
                "private round label",
            ):
                self.assertNotIn(secret, result.content.decode())
        self.client.force_login(self.reader)
        config = self.client.get(reverse("playtests:client_config", args=[self.lab.pk, self.standard_round.pk])).json()
        self.assertEqual(config["label_sha256"], fingerprint)
        self.assertEqual(config, client_configuration(self.standard_round))
        batch = json.loads((ROOT / "contracts/playtests/standard-1/unity-batch.json").read_text())
        batch.update({k: config[k] for k in ("round_id", "build_id", "collection_id")})
        result = verify_export(
            label, {"format_version": 1, "configuration": config, "history_omitted": 0, "batches": [batch]}
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.client.head(self.json_url).status_code, 200)
        self.assertEqual(self.client.post(self.json_url).status_code, 405)

    def test_unscheduled_and_unknown_rounds_are_not_published(self):
        self.assertEqual(self.client.get(reverse("playtests:label", args=[uuid.uuid4()])).status_code, 404)
        self.standard_round.closes_at = None
        self.standard_round.save()
        self.assertEqual(self.client.get(self.page).status_code, 404)
        self.assertEqual(self.client.get(self.json_url).status_code, 404)

    def test_human_download_changes_from_draft_to_final_when_contact_is_frozen(self):
        round_ = self.standard_build.rounds.create(
            label="Human", question="Ready?", closes_at=self.standard_round.closes_at, is_test=False
        )
        self.client.force_login(self.operator)
        args = [self.lab.pk, round_.pk]
        connect = reverse("playtests:connect", args=args)
        url = reverse("playtests:client_config", args=args)
        draft = self.client.get(url)
        self.assertEqual(draft.json()["label_status"], "draft")
        self.assertIn("playtest-draft-", draft["Content-Disposition"])
        self.assertContains(self.client.get(connect), "DRAFT —")
        with translation.override("es"):
            self.assertContains(self.client.get(connect, HTTP_ACCEPT_LANGUAGE="es"), "BORRADOR —")
        with override_settings(PLAYTESTS_OPERATOR_CONTACT="mailto:help@example.org"):
            opened = set_collection(round_, "open")
        set_collection(opened, "pause")
        final = self.client.get(url)
        self.assertEqual(final.json()["label_status"], "final")
        self.assertEqual(final.json()["label_sha256"], opened.label_sha256)
        self.assertNotEqual(final.json()["label_sha256"], draft.json()["label_sha256"])
        self.assertIn("playtest-final-", final["Content-Disposition"])
        self.assertContains(self.client.get(connect), "FINAL —")
        with translation.override("es"):
            self.assertContains(
                self.client.get(connect, HTTP_ACCEPT_LANGUAGE="es"), "FINAL — La etiqueta de datos ya está fija."
            )

    def test_comments_change_hash_before_open_and_freeze_after_open(self):
        original = label_sha256(round_label(self.standard_round))
        self.standard_round.comments_enabled = True
        self.standard_round.save()
        self.assertNotEqual(label_sha256(round_label(self.standard_round)), original)
        self.standard_round.open()
        self.standard_round.comments_enabled = False
        with self.assertRaises(ValidationError):
            self.standard_round.save()
        self.standard_round.refresh_from_db()
        self.assertTrue(self.standard_round.comments_enabled)

    def test_open_snapshot_survives_admin_changes_resume_and_new_round(self):
        round_ = set_collection(self.standard_round, "open")
        original = self.client.get(self.json_url)
        original_config = client_configuration(round_)
        self.assertEqual(bytes(round_.label_canonical), original.content)
        self.assertEqual(round_.label_sha256, hashlib.sha256(original.content).hexdigest())
        game = round_.build.project.project
        game.title = "Renamed game"
        game.save()
        game.studio.name = "Renamed studio"
        game.studio.save()
        with override_settings(
            PLAYTESTS_OPERATOR_NAME="New operator",
            PLAYTESTS_OPERATOR_CONTACT="mailto:new@example.edu",
            PUBLIC_BASE_URL="https://new.example.invalid",
            PLAYTESTS_INGESTION_LIMITS={"max_comment_characters": 100, "max_comments_per_run": 2},
        ):
            response = self.client.get(self.json_url)
            self.assertEqual(response.content, original.content)
            self.assertEqual(response["ETag"], original["ETag"])
            self.assertEqual(client_configuration(round_), original_config)
            self.assertContains(self.client.get(self.page), original.json()["game"]["title"])
            round_ = set_collection(set_collection(round_, "pause"), "open")
            self.assertEqual(round_.label_sha256, original_config["label_sha256"])
            self.assertEqual(bytes(round_.label_canonical), original.content)
            fresh = PlaytestRound.objects.create(
                build=self.standard_build,
                label="New round",
                question="New question",
                closes_at=timezone.now() + timedelta(days=2),
                is_test=True,
            )
            fresh.open()
            label = round_label(fresh)
            self.assertEqual(label["game"], {"title": "Renamed game", "studio": "Renamed studio"})
            self.assertEqual(label["operator"]["contact"], "mailto:new@example.edu")
            self.assertEqual(label["comments"]["max_characters"], 100)
            self.assertNotEqual(fresh.label_sha256, round_.label_sha256)
        for field, value in (("label_canonical", b"{}"), ("label_sha256", "0" * 64)):
            round_.refresh_from_db()
            setattr(round_, field, value)
            with self.assertRaises(ValidationError):
                round_.save()
        round_.refresh_from_db()
        round_.close()
        with self.assertRaises(ValidationError):
            set_collection(round_, "open")

    def test_migration_snapshots_existing_open_rounds(self):
        # Reproduce pre-migration rows, whose open time predates label storage.
        PlaytestRound.objects.filter(pk=self.standard_round.pk).update(opened_at=timezone.now())
        migration = import_module("apps.playtests.migrations.0011_playtestround_label_canonical_and_more")
        migration.freeze_open_labels(apps, SimpleNamespace(connection=connection))
        self.standard_round.refresh_from_db()
        content = bytes(self.standard_round.label_canonical)
        self.assertEqual(self.standard_round.label_sha256, hashlib.sha256(content).hexdigest())
        self.assertEqual(self.client.get(self.json_url).content, content)
        with override_settings(PLAYTESTS_OPERATOR_NAME="Changed after migration"):
            migration.freeze_open_labels(apps, SimpleNamespace(connection=connection))
            self.assertEqual(self.client.get(self.json_url).content, content)

    def test_registry_models_reject_controls_on_save_and_full_clean(self):
        game = self.standard_round.build.project.project
        for model, field in ((game, "title"), (game.studio, "name")):
            old = getattr(model, field)
            for control in ("\n", "\x1b", "\x85", "\u200b", "\u2028", "\u202e", "\u2066"):
                setattr(model, field, "Name" + control)
                with self.assertRaises(ValidationError):
                    model.full_clean()
                with self.assertRaises(ValidationError):
                    model.save()
            setattr(model, field, old)

    def test_player_commands_use_consent_placeholder_and_explain_downloads(self):
        page = self.client.get(self.page)
        self.assertContains(page, '--expect-sha256 "CODE_SHOWN_IN_GAME"')
        self.assertNotContains(page, "--expect-sha256 " + label_sha256(round_label(self.standard_round)))
        self.assertContains(page, "Get the verifier")
        self.assertContains(page, "playtest menu")
        self.assertContains(page, "Data is sent to")
        for name in ("Run coverage", "Session modes", "Event fields", "Capture gaps", "queue_full", "missing_events"):
            self.assertContains(page, name)

    def test_effective_comment_policy_and_contact_appear_without_operational_settings(self):
        with override_settings(
            PLAYTESTS_OPERATOR_CONTACT="mailto:synthetic@example.edu",
            PLAYTESTS_INGESTION_LIMITS={"max_comment_characters": 100, "max_comments_per_run": 2},
        ):
            label = round_label(self.standard_round)
            self.assertEqual(label["comments"]["max_characters"], 100)
            self.assertEqual(label["comments"]["max_per_run"], 2)
            self.assertEqual(label["operator"]["contact"], "mailto:synthetic@example.edu")
            page = self.client.get(self.page)
            self.assertContains(page, "Send just that ID")
            self.assertNotContains(page, "Ask the organizer")
            self.assertNotIn("requests_", json.dumps(label))

    def test_spanish_public_label_and_links_in_review_and_connect(self):
        with translation.override("es"):
            response = self.client.get(self.page, HTTP_ACCEPT_LANGUAGE="es")
            self.assertContains(response, "Etiqueta de datos")
            self.assertContains(response, "Antes de compartir")
            self.assertContains(response, "un canal privado")
        self.client.force_login(self.reader)
        self.assertContains(
            self.client.get(reverse("playtests:connect", args=[self.lab.pk, self.standard_round.pk])), self.page
        )
        self.assertContains(
            self.client.get(reverse("playtests:review_round", args=[self.lab.pk, self.standard_round.pk])), self.page
        )


class OperatorContactTests(SimpleTestCase):
    def test_settings_fail_closed_for_invalid_contact(self):
        env = {**os.environ, "DJANGO_ENV": "production", "DJANGO_DEBUG": "true", "PYTHONDONTWRITEBYTECODE": "1"}
        for contact, valid in (
            ("", True),
            ("https://example.edu/contact", True),
            ("mailto:playtests@example.edu", True),
            ("http://example.edu", False),
            ("javascript:alert(1)", False),
            ("https://user:pass@example.edu", False),
        ):
            result = subprocess.run(
                [sys.executable, "-c", "import config.settings"],
                env={**env, "PLAYTESTS_OPERATOR_CONTACT": contact},
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode == 0, valid, contact)
            if not valid:
                self.assertIn("ImproperlyConfigured", result.stderr)

    def test_settings_reject_operator_control_characters(self):
        env = {**os.environ, "DJANGO_ENV": "production", "DJANGO_DEBUG": "true", "PYTHONDONTWRITEBYTECODE": "1"}
        for name in ("Name\nspoof", "Name\x1b[8m", "Name\u202e", "Name\u200b"):
            result = subprocess.run(
                [sys.executable, "-c", "import config.settings"],
                env={**env, "PLAYTESTS_OPERATOR_NAME": name},
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("ImproperlyConfigured", result.stderr)
