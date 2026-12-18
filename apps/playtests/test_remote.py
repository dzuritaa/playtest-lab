"""Independent configuration/API/CLI proofs; no reference-game fixture is used."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import timedelta
import hashlib
import io
import json
from pathlib import Path
import secrets
import tempfile
from unittest import TestCase as UnitTestCase
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection
from django.test import Client, LiveServerTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from playtest_lab.cli import main

from .adapters import ADAPTERS, configure_registries
from .checks import check_stored_adapters
from .configuration import apply_manifest, create_game
from .models import PlaytestAccessToken, PlaytestBuild, PlaytestProject, PlaytestRound, PlaytestRun
from .tests import healthy_purge

ROOT = Path(__file__).resolve().parents[2]


def spec(project_id):
    document = json.loads((ROOT / "examples/signal-garden/playtest.spec.example.json").read_text())
    document["project_id"] = str(project_id)
    document["build"]["id"] = str(uuid.uuid4())
    document["round"]["id"] = str(uuid.uuid4())
    document["round"]["closes_at"] = (timezone.now() + timedelta(days=2)).isoformat()
    return document


def credential(project, scope="read_configure"):
    secret = "ptl_" + secrets.token_urlsafe(32)
    token = PlaytestAccessToken.objects.create(
        project=project,
        label="Integration",
        scope=scope,
        digest=hashlib.sha256(secret.encode()).hexdigest(),
        expires_at=timezone.now() + timedelta(days=1),
    )
    return secret, token


class RemoteFixture(UnitTestCase):
    def setUp(self):
        super().setUp()
        saved = dict(ADAPTERS)
        self.addCleanup(lambda: (ADAPTERS.clear(), ADAPTERS.update(saved)))
        configure_registries([])
        healthy_purge()
        self.project = create_game("Signal Garden", studio_name="Independent example")
        self.spec = spec(self.project.pk)
        self.secret, self.token = credential(self.project)
        self.client = Client(enforce_csrf_checks=True)
        self.base = f"/api/playtests/v1/projects/{self.project.pk}/"
        self.headers = {"HTTP_AUTHORIZATION": "Bearer " + self.secret}

    def apply(self, *, dry=False, document=None, headers=None):
        return self.client.post(
            self.base + "apply/" + ("?dry_run=true" if dry else ""),
            json.dumps(document or self.spec),
            content_type="application/json",
            **(self.headers if headers is None else headers),
        )

    def endpoint(self, name):
        return self.base + f"rounds/{self.spec['round']['id']}/{name}/"


@override_settings(
    PLAYTESTS_COLLECTION_ENABLED=True,
    PUBLIC_BASE_URL="https://playtests.example.invalid",
    PLAYTESTS_ADAPTER_REGISTRIES=[],
)
class RemoteTests(RemoteFixture, TestCase):
    def test_dry_run_and_retry_are_atomic_and_definition_is_immutable(self):
        first = self.apply(dry=True)
        self.assertEqual(first.status_code, 200, first.content)
        self.assertFalse(PlaytestBuild.objects.exists())
        self.assertFalse(PlaytestRound.objects.exists())
        self.assertEqual(self.apply().status_code, 200)
        second = self.apply().json()
        self.assertEqual(second["build"]["action"], "unchanged")
        self.assertEqual(second["round"]["action"], "unchanged")
        self.assertEqual(PlaytestRound.objects.count(), 1)
        self.assertTrue(PlaytestRound.objects.get().collection_paused)
        self.assertFalse(PlaytestRound.objects.get().comments_enabled)
        self.spec["build"]["definition"]["checkpoints"].append("new_observation")
        rejected = self.apply()
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(rejected.json()["error"]["code"], "build_conflict")

    def test_comment_opt_in_survives_legacy_retries_and_conflicting_manifests(self):
        self.spec["round"]["comments_enabled"] = "true"
        self.assertEqual(self.apply().status_code, 422)
        self.spec["round"]["comments_enabled"] = True
        self.assertEqual(self.apply().status_code, 200)
        del self.spec["round"]["comments_enabled"]
        self.assertEqual(self.apply().json()["round"]["action"], "unchanged")
        self.spec["round"]["comments_enabled"] = False
        self.assertEqual(self.apply().json()["error"]["code"], "round_conflict")
        self.assertTrue(PlaytestRound.objects.get().comments_enabled)

    def test_invalid_round_rolls_back_build_and_unknown_properties_have_paths(self):
        self.spec["round"]["browser_origin"] = "http://bad.invalid/path"
        rejected = self.apply()
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(rejected.json()["error"]["path"], "/round/browser_origin")
        self.assertFalse(PlaytestBuild.objects.exists())
        self.spec["round"]["browser_origin"] = ""
        self.spec["build"]["definition"]["events"][0]["fields"][1]["min"] = 1000
        self.assertEqual(self.apply().json()["error"]["path"], "/build/definition")
        self.spec["build"]["definition"]["events"][0]["fields"][1]["min"] = 0
        self.spec["round"]["email"] = "private@example.invalid"
        response = self.apply()
        self.assertEqual(response.status_code, 422)
        self.assertNotIn(b"private@example", response.content)

    def test_credentials_are_scoped_expiring_revocable_and_cookies_do_not_authenticate(self):
        self.assertEqual(self.apply(headers={}).status_code, 401)
        self.client.force_login(get_user_model().objects.create_superuser("operator", "", "password"))
        self.assertEqual(self.apply(headers={}).status_code, 401)
        self.token.scope = "read"
        self.token.save()
        self.assertEqual(self.apply().status_code, 403)
        self.token.scope = "read_configure"
        self.token.expires_at = timezone.now() - timedelta(seconds=1)
        self.token.save()
        self.assertEqual(self.apply().status_code, 401)
        self.token.expires_at = timezone.now() + timedelta(days=1)
        self.token.revoked_at = timezone.now()
        self.token.save()
        self.assertEqual(self.apply().status_code, 401)
        self.assertNotIn(self.secret, str(list(PlaytestAccessToken.objects.values())))

    def test_other_project_cannot_read_or_write_and_configure_cannot_read_report(self):
        other = create_game("Other", studio_name="Other")
        secret, _ = credential(other)
        self.assertEqual(self.apply(headers={"HTTP_AUTHORIZATION": "Bearer " + secret}).status_code, 403)
        self.apply()
        self.token.scope = "configure"
        self.token.save()
        response = self.client.get(self.endpoint("report"), **self.headers)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.token.scope = "read_configure"
        self.token.save()
        foreign_round = self.base + f"rounds/{uuid.uuid4()}/report/"
        self.assertEqual(self.client.get(foreign_round, **self.headers).status_code, 404)

    @override_settings(PLAYTESTS_OPERATOR_CONTACT=None)
    def test_human_round_needs_a_deletion_contact_before_first_open(self):
        self.spec["round"]["is_test"] = False
        self.assertEqual(self.apply().status_code, 200)
        url = self.endpoint("open/collection")
        denied = self.client.post(url, **self.headers)
        self.assertEqual(denied.status_code, 422)
        self.assertEqual(denied.json()["error"]["code"], "operator_contact_required")
        self.assertIn("PLAYTESTS_OPERATOR_CONTACT", denied.json()["error"]["message"])
        draft = PlaytestRound.objects.get()
        self.assertTrue(draft.collection_paused)
        self.assertIsNone(draft.opened_at)
        self.assertIsNone(draft.label_canonical)
        with override_settings(PLAYTESTS_OPERATOR_CONTACT="mailto:help@example.org"):
            self.assertEqual(self.client.post(url, **self.headers).status_code, 200)
        draft.refresh_from_db()
        self.assertEqual(json.loads(bytes(draft.label_canonical))["operator"]["contact"], "mailto:help@example.org")
        self.assertFalse(draft.collection_paused)

    def test_collection_controls_and_public_configuration(self):
        self.apply()
        config = self.client.get(self.endpoint("config"), **self.headers).json()["configuration"]
        self.assertNotIn("token", config)
        self.assertEqual(config["definition"], self.spec["build"]["definition"])
        self.assertEqual(self.client.post(self.endpoint("open/collection"), **self.headers).status_code, 200)
        self.assertEqual(self.client.post(self.endpoint("open/collection"), **self.headers).status_code, 200)
        status = self.client.get(self.endpoint("status"), **self.headers).json()
        self.assertTrue(status["accepts_collection"])
        self.assertEqual(status["runs"], 0)
        self.assertEqual(self.client.post(self.endpoint("pause/collection"), **self.headers).status_code, 200)
        round_ = PlaytestRound.objects.get()
        round_.revoke()
        self.assertEqual(self.client.post(self.endpoint("open/collection"), **self.headers).status_code, 422)

    def test_reference_upgrade_preflight_blocks_missing_historical_builds(self):
        self.apply()
        PlaytestBuild.objects.update(adapter="awakening-6", telemetry_definition={})
        problems = check_stored_adapters(None, databases=["default"])
        self.assertEqual(problems[0].id, "playtests.E012")
        with self.assertRaises(CommandError):
            call_command("playtest_adapters", "--check", stdout=io.StringIO())
        with override_settings(PLAYTESTS_ADAPTER_REGISTRIES=["adapters_builtin"]):
            self.assertEqual(check_stored_adapters(None, databases=["default"]), [])

    def test_stored_adapter_preflight_lets_startup_continue_without_database(self):
        with patch.object(connection.introspection, "table_names", side_effect=OperationalError("unreachable")):
            self.assertEqual(check_stored_adapters(None, databases=["default"]), [])

    def test_local_provision_and_revoke_keep_secret_in_new_file_only(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "operator.token"
            out = io.StringIO()
            call_command(
                "playtest_access",
                "create",
                "--game",
                "External game",
                "--studio",
                "External studio",
                "--label",
                "CI",
                "--scope",
                "read_configure",
                "--output",
                str(path),
                stdout=out,
            )
            result = json.loads(out.getvalue())
            self.assertNotIn(path.read_text().strip(), out.getvalue())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertTrue(PlaytestProject.objects.filter(pk=result["project_id"]).exists())
            with self.assertRaises(CommandError):
                call_command(
                    "playtest_access",
                    "create",
                    "--project",
                    str(self.project.pk),
                    "--label",
                    "CI",
                    "--scope",
                    "read",
                    "--output",
                    str(path),
                )
            call_command("playtest_access", "revoke", result["token_id"], stdout=io.StringIO())
            self.assertIsNotNone(PlaytestAccessToken.objects.get(pk=result["token_id"]).revoked_at)


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True, PLAYTESTS_ADAPTER_REGISTRIES=[])
class IndependentCliTests(RemoteFixture, LiveServerTestCase):
    def call(self, *arguments):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = main(["--json", *map(str, arguments)])
        self.assertEqual(status, 0, err.getvalue())
        return json.loads(out.getvalue())

    def test_cli_to_http_ingestion_report_and_next_build_without_reference_games(self):
        self.spec["server_url"] = self.live_server_url
        with tempfile.TemporaryDirectory() as folder, override_settings(PUBLIC_BASE_URL=self.live_server_url):
            path, token, config = [
                Path(folder) / name for name in ("playtest.spec.json", "agent.token", "configuration.json")
            ]
            path.write_text(json.dumps(self.spec))
            token.write_text(self.secret)
            common = ["--manifest", path, "--token-file", token]
            self.call("validate", path)
            self.call("apply", path, "--token-file", token, "--dry-run")
            self.assertFalse(PlaytestBuild.objects.exists())
            self.call("apply", path, "--token-file", token)
            self.call("apply", path, "--token-file", token)
            round_id = self.spec["round"]["id"]
            draft = self.call("config", "export", round_id, *common, "--output", Path(folder) / "draft.json")
            self.assertEqual(draft["label_status"], "draft")
            self.assertIn("FINAL", draft["warning"])
            self.call("round", "open", round_id, *common)
            final = self.call("config", "export", round_id, *common, "--output", config)
            self.assertEqual(final["label_status"], "final")
            self.assertNotIn("warning", final)
            settings_ = json.loads(config.read_text())
            # Shared envelope only; every observation belongs to this independent example.
            batch = json.loads((ROOT / "contracts/playtests/standard-1/batch.json").read_text())
            batch.update(**{key: settings_[key] for key in ("collection_id", "round_id", "build_id")})
            batch["events"][1]["data"]["name"] = "workshop_entered"
            batch["events"][2]["data"]["name"] = "relay_repaired"
            batch["events"][3]["data"]["name"] = "garden_powered"
            batch["events"].insert(
                -1,
                {
                    **deepcopy(batch["events"][-1]),
                    "event_id": str(uuid.uuid4()),
                    "type": "custom_event",
                    "data": {"name": "relay_attempt", "properties": {"solved": True, "rotations": 3, "tool": "prism"}},
                },
            )
            for sequence, event in enumerate(batch["events"], 1):
                event["sequence"] = sequence
            response = self.client.post(
                "/api/playtests/v1/batches/", json.dumps(batch), content_type="application/json"
            )
            self.assertEqual(response.status_code, 201, response.content)
            self.assertEqual(self.call("status", round_id, *common)["runs"], 1)
            report = self.call("report", round_id, *common)
            self.assertTrue(report["is_test"])
            self.assertEqual(report["summary"]["observed_runs"], 1)
            self.assertEqual(report["summary"]["checkpoints"][0], {"name": "workshop_entered", "runs": 1})
            self.assertEqual(
                {row["name"] for row in report["summary"]["metrics"]},
                {"relay_attempt.solved", "relay_attempt.rotations", "relay_attempt.tool"},
            )
            self.spec["build"]["id"] = str(uuid.uuid4())
            self.spec["build"]["source_revision"] = "signal-garden-2"
            self.spec["build"]["definition"]["events"].append({"name": "hint_requested", "fields": []})
            self.spec["round"]["id"] = str(uuid.uuid4())
            self.spec["round"]["is_test"] = False
            path.write_text(json.dumps(self.spec))
            self.call("apply", path, "--token-file", token)
            report = self.call("report", self.spec["round"]["id"], *common)
            self.assertFalse(report["is_test"])
            self.assertEqual(report["summary"]["total_runs"], 0)
            self.assertEqual(PlaytestBuild.objects.count(), 2)
            self.assertEqual(PlaytestRun.objects.count(), 1)


@skipUnless(connection.vendor == "postgresql", "PostgreSQL concurrency proof")
class ConfigurationConcurrencyTests(TransactionTestCase):
    def test_concurrent_retries_with_distinct_connections_create_one_build_and_round(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        from django.db import connections

        project = create_game("Concurrent", studio_name="Example")
        manifest = spec(project.pk)
        barrier = Barrier(2)

        def apply_once():
            try:
                barrier.wait(timeout=10)
                return apply_manifest(project, manifest)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: apply_once(), range(2)))
        self.assertEqual(PlaytestBuild.objects.count(), 1)
        self.assertEqual(PlaytestRound.objects.count(), 1)
        self.assertEqual({result["build"]["action"] for result in results}, {"create", "unchanged"})
