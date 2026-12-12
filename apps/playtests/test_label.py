"""Published labels are the same declarations bound into the downloaded config."""

from copy import deepcopy
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from playtest_lab.label import canonical_bytes, label_sha256, verify_export

from .configuration import client_configuration, round_label
from .models import PlaytestBuild, PlaytestRound
from .tests import LabFixture

ROOT = Path(__file__).resolve().parents[2]


@override_settings(
    PUBLIC_BASE_URL="https://playtests.example.invalid",
    PLAYTESTS_OPERATOR_NAME="Example School playtests",
    PLAYTESTS_OPERATOR_CONTACT=None,
)
class PublishedLabelTests(LabFixture):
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

    def test_legacy_unscheduled_and_unknown_rounds_are_not_published(self):
        self.assertEqual(self.client.get(reverse("playtests:label", args=[self.round.pk])).status_code, 404)
        self.standard_round.closes_at = None
        self.standard_round.save()
        self.assertEqual(self.client.get(self.page).status_code, 404)
        self.assertEqual(self.client.get(self.json_url).status_code, 404)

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

    def test_effective_comment_policy_and_contact_appear_without_operational_settings(self):
        with override_settings(
            PLAYTESTS_OPERATOR_CONTACT="mailto:synthetic@example.edu",
            PLAYTESTS_INGESTION_LIMITS={"max_comment_characters": 100, "max_comments_per_run": 2},
        ):
            label = round_label(self.standard_round)
            self.assertEqual(label["comments"]["max_characters"], 100)
            self.assertEqual(label["comments"]["max_per_run"], 2)
            self.assertEqual(label["operator"]["contact"], "mailto:synthetic@example.edu")
            self.assertNotIn("requests_", json.dumps(label))

    def test_spanish_public_label_and_links_in_review_and_connect(self):
        with translation.override("es"):
            response = self.client.get(self.page, HTTP_ACCEPT_LANGUAGE="es")
            self.assertContains(response, "Etiqueta de datos")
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
