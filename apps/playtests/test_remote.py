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
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, connection
from django.test import Client, LiveServerTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.registry.models import Project, Studio
from playtest_lab.cli import main

from .adapters import ADAPTERS, configure_registries
from .checks import check_stored_adapters
from .configuration import apply_manifest, create_game, set_collection
from .models import PlaytestAccessToken, PlaytestBuild, PlaytestMembership, PlaytestProject, PlaytestRound, PlaytestRun
from .permissions import can_configure, can_review, is_operator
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
    def test_configure_token_cannot_open_human_or_nonstandard_rounds_and_operator_still_needs_contact(self):
        self.spec["round"]["is_test"] = False
        self.assertEqual(self.apply().status_code, 200)
        open_url = self.endpoint("open/collection")
        pause_url = self.endpoint("pause/collection")
        for contact in (None, "mailto:help@example.org"):
            with override_settings(PLAYTESTS_OPERATOR_CONTACT=contact):
                denied = self.client.post(open_url, **self.headers)
            self.assertEqual(denied.status_code, 403)
            self.assertEqual(denied.json()["error"]["code"], "operator_required")
        draft = PlaytestRound.objects.get()
        self.assertTrue(draft.collection_paused)
        self.assertIsNone(draft.opened_at)
        self.assertIsNone(draft.label_canonical)
        # Operator-side opening still requires PLAYTESTS_OPERATOR_CONTACT.
        with self.assertRaises(ValidationError) as exc:
            set_collection(draft, "open")
        self.assertEqual(exc.exception.code, "operator_contact_required")
        with override_settings(PLAYTESTS_OPERATOR_CONTACT="mailto:help@example.org"):
            opened = set_collection(draft, "open")
        self.assertEqual(json.loads(bytes(opened.label_canonical))["operator"]["contact"], "mailto:help@example.org")
        self.assertFalse(opened.collection_paused)
        # A project token may still pause an open human round, but cannot resume it.
        paused = self.client.post(pause_url, **self.headers)
        self.assertEqual(paused.status_code, 200)
        self.assertTrue(paused.json()["paused"])
        with override_settings(PLAYTESTS_OPERATOR_CONTACT="mailto:help@example.org"):
            resumed = self.client.post(open_url, **self.headers)
        self.assertEqual(resumed.status_code, 403)
        self.assertEqual(resumed.json()["error"]["code"], "operator_required")
        # Non-standard rounds cannot be controlled through the standard-1 CLI endpoint.
        PlaytestBuild.objects.filter(pk=opened.build_id).update(adapter="starter-1", telemetry_definition={})
        for url in (open_url, pause_url):
            response = self.client.post(url, **self.headers)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["error"]["code"], "round_unavailable")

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

    @override_settings(MAINTENANCE_MAX_AGE_MINUTES=15)
    def test_status_distinguishes_retention_pause_and_read_endpoints_do_not_lock_tokens(self):
        from django.core.cache import cache

        from apps.core.models import MaintenanceHeartbeat

        from .collection import clear_retention_cache

        self.addCleanup(cache.clear)
        self.apply()
        self.assertEqual(self.client.post(self.endpoint("open/collection"), **self.headers).status_code, 200)
        MaintenanceHeartbeat.objects.all().update(last_success_at=timezone.now() - timedelta(minutes=16))
        clear_retention_cache()
        status = self.client.get(self.endpoint("status"), **self.headers).json()
        self.assertFalse(status["accepts_collection"])
        self.assertEqual(status["collection_error"], "retention_paused")
        with patch.object(PlaytestAccessToken.objects.__class__, "select_for_update") as lock:
            for name in ("status", "config", "report"):
                self.assertEqual(self.client.get(self.endpoint(name), **self.headers).status_code, 200)
            lock.assert_not_called()

    def test_reference_upgrade_preflight_blocks_missing_historical_builds(self):
        self.apply()
        PlaytestBuild.objects.update(adapter="external-1", telemetry_definition={})
        problems = check_stored_adapters(None, databases=["default"])
        self.assertEqual(problems[0].id, "playtests.E012")
        with self.assertRaises(CommandError):
            call_command("playtest_adapters", "--check", stdout=io.StringIO())
        with tempfile.TemporaryDirectory() as folder:
            registry = Path(folder) / "external.registry.json"
            starter = Path(__file__).resolve().parents[2] / "contracts/playtests/starter"
            registry.write_text(
                json.dumps(
                    {
                        "envelope_version": "1.0",
                        "adapters": {
                            "external-1": {
                                "label": "External 1",
                                "api_version": 1,
                                "module": "apps.playtests.adapters.starter",
                                "schema": str(starter / "batch.schema.json"),
                                "fixtures": str(starter / "manifest.json"),
                                "rulesets": ["starter-1"],
                                "status": "active",
                            }
                        },
                    }
                )
            )
            with override_settings(PLAYTESTS_ADAPTER_REGISTRIES=[str(registry)]):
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
            # Signal Garden: one complete run, a partial ending with a gap, and a start without an ending.
            partial = deepcopy(batch["events"][2:])
            partial[0].update(type="capture_gap", data={"reason": "queue_full", "missing_events": 2})
            for coverage, events in (("partial", partial), ("from_start", deepcopy(batch["events"][:2]))):
                ids = {key: str(uuid.uuid4()) for key in ("tester_id", "run_id", "session_id", "batch_id")}
                for event in events:
                    event["event_id"] = str(uuid.uuid4())
                body = {**batch, **ids, "coverage": coverage, "events": events}
                response = self.client.post(
                    "/api/playtests/v1/batches/", json.dumps(body), content_type="application/json"
                )
                self.assertEqual(response.status_code, 201, response.content)
            report = self.call("report", round_id, *common)
            self.assertTrue(report["is_test"])
            expected = {
                "observed_runs": 3,
                "started": 2,
                "finished": 2,
                "unfinished": 1,
                "complete_runs": 1,
                "partial_runs": 1,
                "runs_with_gaps": 1,
            }
            self.assertEqual({key: report["summary"].get(key) for key in expected}, expected)
            self.assertEqual(report["summary"]["checkpoints"][0], {"name": "workshop_entered", "runs": 2})
            self.assertEqual(
                {row["name"] for row in report["summary"]["metrics"]},
                {"relay_attempt.solved", "relay_attempt.rotations", "relay_attempt.tool"},
            )
            self.client.force_login(get_user_model().objects.create_superuser("operator"))
            url = f"/playtests/review/projects/{self.project.pk}/rounds/{round_id}/aggregates/"
            download = self.client.get(url)
            self.assertEqual(download.status_code, 200)
            self.assertEqual(
                download.json(),
                {
                    "report_version": "1.0",
                    "scope": "aggregate_only",
                    "adapter": "standard-1",
                    "is_test": True,
                    "summary": report["summary"],
                },
            )
            # Future fields in the internal summary must not expand the download.
            expanded = deepcopy(report["summary"])
            expanded["tester_id"] = batch["tester_id"]
            for key in ("outcomes", "event_counts", "checkpoints", "transitions", "metrics"):
                expanded[key][0]["note"] = "private text"
            for metric in expanded["metrics"]:
                metric["values"]["private"] = 1
                for option in metric["options"]:
                    option["run_id"] = batch["run_id"]
            with patch("apps.playtests.review.cohort", return_value=expanded):
                self.assertEqual(self.client.get(url).json(), download.json())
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
            self.assertEqual({key: report["summary"][key] for key in expected}, dict.fromkeys(expected, 0))
            self.assertEqual(PlaytestBuild.objects.count(), 2)
            self.assertEqual(PlaytestRun.objects.count(), 3)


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


@override_settings(PLAYTESTS_ADAPTER_REGISTRIES=[])
class CohortCommandTests(TestCase):
    def _run(self, *args):
        out, err = io.StringIO(), io.StringIO()
        call_command("playtest_cohort", *args, stdout=out, stderr=err)
        return json.loads(out.getvalue()), out.getvalue(), err.getvalue()

    def test_dry_run_validates_and_plans_without_writing_db_or_output_file(self):
        User = get_user_model()
        with tempfile.TemporaryDirectory() as folder:
            cohort_path = Path(folder) / "cohort.json"
            output_path = Path(folder) / "credentials.json"
            cohort_path.write_text(
                json.dumps(
                    {
                        "teams": [
                            {
                                "title": "Signal Garden",
                                "studio": "Team Alpha",
                                "members": [
                                    {"username": "ana", "role": "maintainer"},
                                    {"username": "luis", "role": "reviewer"},
                                ],
                            },
                            {
                                "title": "Moon Foundry",
                                "members": [
                                    {"username": "carla", "role": "maintainer"},
                                    {"username": "luis", "role": "reader"},
                                ],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            summary, _, _ = self._run("--input", str(cohort_path), "--output", str(output_path), "--dry-run")
            self.assertTrue(summary["ok"])
            self.assertTrue(summary["dry_run"])
            self.assertEqual(summary["credentials_written"], 0)
            self.assertEqual(
                summary["counts"],
                {
                    "teams_created": 2,
                    "teams_reused": 0,
                    "users_created": 3,
                    "users_existing": 0,
                    "memberships_created": 4,
                    "memberships_updated": 0,
                    "memberships_unchanged": 0,
                },
            )
            self.assertEqual(summary["teams"][1]["studio"], "Moon Foundry")
            self.assertIsNone(summary["teams"][0]["project_id"])
            self.assertFalse(output_path.exists())
            self.assertFalse(PlaytestProject.objects.exists())
            self.assertFalse(Studio.objects.exists())
            self.assertFalse(User.objects.exists())
            self.assertFalse(PlaytestMembership.objects.exists())

            # Dry-run also works without --output.
            summary_no_out, _, _ = self._run("--input", str(cohort_path), "--dry-run")
            self.assertEqual(summary_no_out["counts"]["teams_created"], 2)

    def test_json_provisioning_writes_mode_0600_credentials_only_to_file_and_grants_no_staff_flags(self):
        User = get_user_model()
        with tempfile.TemporaryDirectory() as folder:
            cohort_path = Path(folder) / "cohort.json"
            output_path = Path(folder) / "credentials.json"
            cohort_path.write_text(
                json.dumps(
                    {
                        "teams": [
                            {
                                "title": "Signal Garden",
                                "studio": "Shared Studio",
                                "members": [
                                    {"username": "ana", "role": "maintainer"},
                                    {"username": "luis", "role": "reviewer", "email": "luis@example.invalid"},
                                    {"username": "diego", "role": "reader"},
                                ],
                            },
                            {
                                "title": "Star Harbor",
                                "studio": "Shared Studio",
                                "members": [
                                    {"username": "luis", "role": "maintainer"},
                                ],
                            },
                            {
                                "title": "Moon Foundry",
                                "members": [
                                    {"username": "carla", "role": "maintainer"},
                                ],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            summary, raw_stdout, raw_stderr = self._run("--input", str(cohort_path), "--output", str(output_path))
            self.assertTrue(summary["ok"])
            self.assertFalse(summary["dry_run"])
            self.assertEqual(summary["credentials_written"], 4)
            self.assertEqual(summary["counts"]["teams_created"], 3)
            self.assertEqual(summary["counts"]["users_created"], 4)
            self.assertEqual(summary["counts"]["memberships_created"], 5)

            # Shared Studio is created once and reused by the second game.
            self.assertEqual(Studio.objects.count(), 2)
            self.assertEqual(summary["teams"][0]["studio_action"], "created")
            self.assertEqual(summary["teams"][1]["studio_action"], "reused")
            self.assertEqual(summary["teams"][2]["studio"], "Moon Foundry")

            # Credentials file has mode 0600 and secrets never appear on stdout/stderr.
            self.assertEqual(output_path.stat().st_mode & 0o777, 0o600)
            creds_doc = json.loads(output_path.read_text(encoding="utf-8"))
            creds_by_user = {item["username"]: item for item in creds_doc["credentials"]}
            self.assertEqual(set(creds_by_user), {"ana", "luis", "diego", "carla"})
            self.assertEqual(len(creds_by_user["luis"]["teams"]), 2)
            for username, entry in creds_by_user.items():
                password = entry["password"]
                self.assertGreaterEqual(len(password), 16)
                self.assertNotIn(password, raw_stdout)
                self.assertNotIn(password, raw_stderr)
                user = User.objects.get(username=username)
                self.assertTrue(user.check_password(password))
                self.assertTrue(user.is_active)
                self.assertFalse(user.is_staff)
                self.assertFalse(user.is_superuser)
                self.assertFalse(is_operator(user))
                self.assertEqual(user.user_permissions.count(), 0)
                self.assertEqual(user.groups.count(), 0)

            # Emails are only stored when explicitly given.
            self.assertEqual(User.objects.get(username="ana").email, "")
            self.assertEqual(User.objects.get(username="luis").email, "luis@example.invalid")

            # Project-scoped roles work as expected.
            signal = PlaytestProject.objects.get(project__title="Signal Garden")
            ana = User.objects.get(username="ana")
            luis = User.objects.get(username="luis")
            diego = User.objects.get(username="diego")
            self.assertTrue(can_configure(ana, signal))
            self.assertTrue(can_review(ana, signal))
            self.assertFalse(can_configure(luis, signal))
            self.assertTrue(can_review(luis, signal))
            self.assertFalse(can_configure(diego, signal))
            self.assertFalse(can_review(diego, signal))

    def test_csv_input_and_idempotent_rerun_with_role_update(self):
        User = get_user_model()
        with tempfile.TemporaryDirectory() as folder:
            csv_path = Path(folder) / "cohort.csv"
            first_out = Path(folder) / "creds-1.json"
            second_out = Path(folder) / "creds-2.json"
            third_out = Path(folder) / "creds-3.json"
            csv_path.write_text(
                "\ufefftitle,studio,username,role,email\n"
                "Orbit Relay,Team Nova,sofia,maintainer,\n"
                "\n"
                "Orbit Relay,Team Nova,mateo,reader,mateo@example.invalid\n"
                "Dust Runner,,elena,maintainer,\n",
                encoding="utf-8",
            )
            first_summary, _, _ = self._run("--input", str(csv_path), "--output", str(first_out))
            self.assertEqual(first_summary["counts"]["teams_created"], 2)
            self.assertEqual(first_summary["counts"]["users_created"], 3)
            self.assertEqual(first_summary["counts"]["memberships_created"], 3)
            original_hash = User.objects.get(username="sofia").password

            # Refuses to overwrite an existing credentials file.
            with self.assertRaises(CommandError):
                self._run("--input", str(csv_path), "--output", str(first_out))

            # Without --reuse-existing, an existing game or account is a conflict: nothing changes, no file remains.
            with self.assertRaisesMessage(CommandError, "already exists. Pass --reuse-existing"):
                self._run("--input", str(csv_path), "--output", str(second_out))
            self.assertFalse(second_out.exists())
            with self.assertRaisesMessage(CommandError, "already exists. Pass --reuse-existing"):
                self._run("--input", str(csv_path), "--dry-run")

            # Idempotent re-run reuses games, studios, users, and memberships without resetting passwords.
            second_summary, _, _ = self._run("--input", str(csv_path), "--output", str(second_out), "--reuse-existing")
            self.assertEqual(
                second_summary["counts"],
                {
                    "teams_created": 0,
                    "teams_reused": 2,
                    "users_created": 0,
                    "users_existing": 3,
                    "memberships_created": 0,
                    "memberships_updated": 0,
                    "memberships_unchanged": 3,
                },
            )
            self.assertEqual(second_summary["credentials_written"], 0)
            self.assertEqual(second_out.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(second_out.read_text(encoding="utf-8")), {"credentials": []})
            self.assertEqual(User.objects.get(username="sofia").password, original_hash)
            self.assertEqual(PlaytestProject.objects.count(), 2)
            self.assertEqual(Studio.objects.count(), 2)

            # Role change and reactivation update membership without resetting password or emitting credentials.
            mateo = User.objects.get(username="mateo")
            orbit = PlaytestProject.objects.get(project__title="Orbit Relay")
            membership = PlaytestMembership.objects.get(project=orbit, user=mateo)
            membership.is_active = False
            membership.save(update_fields=["is_active"])
            csv_path.write_text(
                "title,studio,username,role,email\n"
                "Orbit Relay,Team Nova,sofia,maintainer,\n"
                "Orbit Relay,Team Nova,mateo,maintainer,mateo@example.invalid\n",
                encoding="utf-8",
            )
            third_summary, _, _ = self._run("--input", str(csv_path), "--output", str(third_out), "--reuse-existing")
            self.assertEqual(third_summary["counts"]["memberships_updated"], 1)
            self.assertEqual(third_summary["counts"]["memberships_unchanged"], 1)
            self.assertEqual(third_summary["credentials_written"], 0)
            membership.refresh_from_db()
            self.assertEqual(membership.role, PlaytestMembership.Role.MAINTAINER)
            self.assertTrue(membership.is_active)

    def test_new_team_with_an_existing_game_title_or_username_is_refused_by_default(self):
        User = get_user_model()
        create_game("Proyecto final", studio_name="Cohort 2026")
        User.objects.create_user("ana", password="kept-password")
        with tempfile.TemporaryDirectory() as folder:
            cohort = Path(folder) / "cohort.csv"
            out = Path(folder) / "creds.json"
            for rows in (
                "title,username,role\nProyecto final,nuevo,maintainer\n",
                "title,username,role\nOtro juego,ana,maintainer\n",
            ):
                cohort.write_text(rows, encoding="utf-8")
                with self.assertRaisesMessage(CommandError, "Pass --reuse-existing"):
                    self._run("--input", str(cohort), "--output", str(out))
                self.assertFalse(out.exists())
        self.assertFalse(User.objects.filter(username="nuevo").exists())
        self.assertFalse(PlaytestMembership.objects.exists())
        self.assertEqual(PlaytestProject.objects.count(), 1)

    def test_invalid_inputs_and_mid_transaction_conflict_roll_back_and_remove_output_file(self):
        User = get_user_model()
        create_game("Existing Game", studio_name="Original Studio")
        with tempfile.TemporaryDirectory() as folder:
            out_path = Path(folder) / "creds.json"
            bad_cases = [
                ("bad.txt", "title,username,role\n"),
                ("bad_json.json", "{not valid json"),
                (
                    "bad_role.json",
                    json.dumps({"teams": [{"title": "A", "members": [{"username": "u1", "role": "operator"}]}]}),
                ),
                (
                    "staff_key.json",
                    json.dumps(
                        {"teams": [{"title": "A", "members": [{"username": "u1", "role": "reader", "is_staff": True}]}]}
                    ),
                ),
                (
                    "bad_user.json",
                    json.dumps({"teams": [{"title": "A", "members": [{"username": "bad user", "role": "reader"}]}]}),
                ),
                (
                    "bad_email.json",
                    json.dumps(
                        {"teams": [{"title": "A", "members": [{"username": "u1", "role": "reader", "email": "nope"}]}]}
                    ),
                ),
                ("missing_col.csv", "title,username\nA,u1\n"),
                ("unknown_col.csv", "title,username,role,is_staff\nA,u1,reader,true\n"),
                ("dup_member.csv", "title,username,role\nA,u1,reader\nA,u1,reviewer\n"),
                ("inconsistent_studio.csv", "title,studio,username,role\nA,S1,u1,reader\nA,S2,u2,reviewer\n"),
                ("empty.csv", "title,username,role\n"),
                ("extra_col.csv", "title,username,role\nA,u1,reader,extra\n"),
                (
                    "ctrl_title.json",
                    json.dumps(
                        {"teams": [{"title": "Bad\x00Title", "members": [{"username": "u1", "role": "reader"}]}]}
                    ),
                ),
                (
                    "dup_team.json",
                    json.dumps(
                        {
                            "teams": [
                                {"title": "A", "members": [{"username": "u1", "role": "reader"}]},
                                {"title": "A", "members": [{"username": "u2", "role": "reader"}]},
                            ]
                        }
                    ),
                ),
                (
                    "conflict_email.json",
                    json.dumps(
                        {
                            "teams": [
                                {
                                    "title": "A",
                                    "members": [{"username": "u1", "role": "reader", "email": "a@example.invalid"}],
                                },
                                {
                                    "title": "B",
                                    "members": [{"username": "u1", "role": "reader", "email": "b@example.invalid"}],
                                },
                            ]
                        }
                    ),
                ),
            ]
            for filename, content in bad_cases:
                with self.subTest(case=filename):
                    path = Path(folder) / filename
                    path.write_text(content, encoding="utf-8")
                    with self.assertRaises(CommandError):
                        self._run("--input", str(path), "--output", str(out_path))
                    self.assertFalse(out_path.exists())

            # Missing input file fails cleanly.
            with self.assertRaises(CommandError):
                self._run("--input", str(Path(folder) / "missing.json"), "--dry-run")

            # Without --output and without --dry-run is rejected.
            valid_json = Path(folder) / "valid.json"
            valid_json.write_text(
                json.dumps({"teams": [{"title": "Fresh Game", "members": [{"username": "fresh", "role": "reader"}]}]}),
                encoding="utf-8",
            )
            with self.assertRaises(CommandError):
                self._run("--input", str(valid_json))

            # Mid-transaction error: Team 1 would be created, Team 2 conflicts with Existing Game's studio.
            conflict_path = Path(folder) / "conflict.json"
            conflict_path.write_text(
                json.dumps(
                    {
                        "teams": [
                            {
                                "title": "Rolled Back Game",
                                "studio": "Rolled Back Studio",
                                "members": [{"username": "tempuser", "role": "maintainer"}],
                            },
                            {
                                "title": "Existing Game",
                                "studio": "Wrong Studio",
                                "members": [{"username": "otheruser", "role": "reader"}],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(CommandError):
                self._run("--input", str(conflict_path), "--dry-run")
            with self.assertRaises(CommandError):
                self._run("--input", str(conflict_path), "--output", str(out_path))
            self.assertFalse(out_path.exists())
            self.assertFalse(Project.objects.filter(title="Rolled Back Game").exists())
            self.assertFalse(Studio.objects.filter(name="Rolled Back Studio").exists())
            self.assertFalse(User.objects.filter(username="tempuser").exists())
            self.assertFalse(PlaytestMembership.objects.exists())

            # Unexpected runtime failure also rolls back and removes the credentials file without leaking details.
            with (
                patch(
                    "apps.playtests.management.commands.playtest_cohort.create_game", side_effect=RuntimeError("boom")
                ),
                self.assertRaisesRegex(CommandError, "cohort_provisioning_failed: RuntimeError"),
            ):
                self._run("--input", str(valid_json), "--output", str(out_path))
            self.assertFalse(out_path.exists())
            self.assertFalse(User.objects.filter(username="fresh").exists())
