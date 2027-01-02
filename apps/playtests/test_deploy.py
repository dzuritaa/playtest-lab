"""Tests for PaaS deployment mode, host-exempt healthcheck, startup checks, and maintenance advisory locks."""

from io import StringIO
import json
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.checks import Tags, run_checks
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.test import SimpleTestCase, override_settings

from .checks import check_allowed_hosts_configured, check_build_root_writable, validate_startup_config
from .management.commands.playtest_maintenance import MAINTENANCE_ADVISORY_LOCK_KEY, Command

REPO_ROOT = Path(settings.BASE_DIR)
MAINT_MODULE = "apps.playtests.management.commands.playtest_maintenance"


class HealthCheckMiddlewareTests(SimpleTestCase):
    @override_settings(ALLOWED_HOSTS=["playtests.example.com"], SECURE_SSL_REDIRECT=True)
    def test_healthz_bypasses_allowed_hosts_and_ssl_redirect(self):
        for host in ("healthcheck.railway.app", "10.0.0.5", "169.254.169.254:8000"):
            for path in ("/healthz/", "/healthz"):
                with self.subTest(host=host, path=path):
                    response = self.client.get(path, HTTP_HOST=host)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), {"status": "ok"})
                    self.assertEqual(response["Cache-Control"], "no-store")
                    self.assertEqual(response["X-Content-Type-Options"], "nosniff")
                    self.assertEqual(response["Referrer-Policy"], "no-referrer")
                    self.assertEqual(response["Content-Security-Policy"], settings.CONTENT_SECURITY_POLICY)

                    head = self.client.head(path, HTTP_HOST=host)
                    self.assertEqual(head.status_code, 200)
                    self.assertEqual(head["Cache-Control"], "no-store")

    @override_settings(ALLOWED_HOSTS=["playtests.example.com"])
    def test_disallowed_hosts_still_blocked_on_normal_routes_and_non_get_healthz(self):
        normal = self.client.get("/playtests/", HTTP_HOST="healthcheck.railway.app")
        self.assertEqual(normal.status_code, 400)

        post_healthz = self.client.post("/healthz/", HTTP_HOST="healthcheck.railway.app")
        self.assertEqual(post_healthz.status_code, 400)


class DeploymentChecksTests(SimpleTestCase):
    @patch("apps.playtests.checks.check_stored_adapters", return_value=[])
    def test_empty_allowed_hosts_with_debug_false_triggers_e013(self, _stored):
        with override_settings(DEBUG=False, ALLOWED_HOSTS=[]):
            errors = [item for item in run_checks(tags=[Tags.security]) if item.id == "playtests.E013"]
            self.assertEqual(len(errors), 1)
            with self.assertRaisesRegex(ImproperlyConfigured, "playtests.E013"):
                validate_startup_config()

        with override_settings(DEBUG=True, ALLOWED_HOSTS=[]):
            self.assertEqual(check_allowed_hosts_configured(None), [])

        with override_settings(DEBUG=False, ALLOWED_HOSTS=["playtests.example.com"]):
            self.assertEqual(check_allowed_hosts_configured(None), [])

    def test_build_root_deploy_check_detects_missing_and_unwritable_paths(self):
        with override_settings(PLAYTESTS_BUILD_ROOT="", PLAYTESTS_LOCAL_ONLY=False):
            self.assertEqual(check_build_root_writable(None), [])

        with TemporaryDirectory() as root:
            with override_settings(PLAYTESTS_BUILD_ROOT=root, PLAYTESTS_LOCAL_ONLY=False):
                self.assertEqual(check_build_root_writable(None), [])

            missing = str(Path(root) / "does-not-exist")
            with override_settings(PLAYTESTS_BUILD_ROOT=missing, PLAYTESTS_LOCAL_ONLY=False):
                warnings = [
                    item
                    for item in run_checks(tags=[Tags.security], include_deployment_checks=True)
                    if item.id == "playtests.W004"
                ]
                self.assertEqual(len(warnings), 1)
                self.assertIn("does not exist", warnings[0].msg)

            with override_settings(PLAYTESTS_BUILD_ROOT=missing, PLAYTESTS_LOCAL_ONLY=True):
                self.assertEqual(check_build_root_writable(None), [])

            with (
                override_settings(PLAYTESTS_BUILD_ROOT=root, PLAYTESTS_LOCAL_ONLY=False),
                patch("apps.playtests.checks.tempfile.TemporaryFile", side_effect=PermissionError("read-only")),
            ):
                warnings = check_build_root_writable(None)
                self.assertEqual(len(warnings), 1)
                self.assertEqual(warnings[0].id, "playtests.W004")
                self.assertIn("not writable", warnings[0].msg)


class MaintenanceAdvisoryLockTests(SimpleTestCase):
    def setUp(self):
        self.out, self.err = StringIO(), StringIO()
        self.purge_patch = patch(f"{MAINT_MODULE}.retention.purge", return_value={"complete": True})
        self.rebuild_patch = patch(
            f"{MAINT_MODULE}.summaries.rebuild", return_value={"next_after": None, "complete": True}
        )
        self.ready_patch = patch(f"{MAINT_MODULE}.operations.retention_problems", return_value=[])
        self.sessions_patch = patch(f"{MAINT_MODULE}.clear_expired_sessions")
        self.purge = self.purge_patch.start()
        self.rebuild = self.rebuild_patch.start()
        self.ready = self.ready_patch.start()
        self.sessions = self.sessions_patch.start()
        for patcher in (self.purge_patch, self.rebuild_patch, self.ready_patch, self.sessions_patch):
            self.addCleanup(patcher.stop)

    def test_advisory_lock_flag_parses_and_runs_cleanly_on_sqlite(self):
        parser = Command().create_parser("manage.py", "playtest_maintenance")
        self.assertFalse(parser.parse_args([]).advisory_lock)
        self.assertTrue(parser.parse_args(["--advisory-lock"]).advisory_lock)

        fake_conn = MagicMock(vendor="sqlite")
        with patch(f"{MAINT_MODULE}.connection", fake_conn):
            call_command("playtest_maintenance", once=True, advisory_lock=True, stdout=self.out, stderr=self.err)
        self.purge.assert_called_once()
        fake_conn.cursor.assert_not_called()

    def test_advisory_lock_acquires_and_releases_on_postgresql(self):
        cursor = MagicMock()
        cursor.fetchone.return_value = (True,)
        fake_conn = MagicMock(vendor="postgresql")
        fake_conn.cursor.return_value.__enter__.return_value = cursor

        with patch(f"{MAINT_MODULE}.connection", fake_conn):
            call_command("playtest_maintenance", once=True, advisory_lock=True, stdout=self.out, stderr=self.err)

        self.purge.assert_called_once()
        executed = [call.args for call in cursor.execute.call_args_list]
        self.assertEqual(
            executed,
            [
                ("SELECT pg_try_advisory_lock(%s)", [MAINTENANCE_ADVISORY_LOCK_KEY]),
                ("SELECT pg_advisory_unlock(%s)", [MAINTENANCE_ADVISORY_LOCK_KEY]),
            ],
        )

    def test_advisory_lock_skips_cycle_when_held_by_another_replica(self):
        cursor = MagicMock()
        cursor.fetchone.return_value = (False,)
        fake_conn = MagicMock(vendor="postgresql")
        fake_conn.cursor.return_value.__enter__.return_value = cursor

        with patch(f"{MAINT_MODULE}.connection", fake_conn):
            call_command("playtest_maintenance", once=True, advisory_lock=True, stdout=self.out, stderr=self.err)

        self.purge.assert_not_called()
        self.assertEqual(json.loads(self.out.getvalue().strip()), {"skipped": "advisory_lock_held"})

    def test_advisory_lock_database_error_warns_and_fails_once(self):
        fake_conn = MagicMock(vendor="postgresql")
        fake_conn.cursor.side_effect = DatabaseError("db down")

        with (
            patch(f"{MAINT_MODULE}.connection", fake_conn),
            self.assertRaises(CommandError),
        ):
            call_command("playtest_maintenance", once=True, advisory_lock=True, stdout=self.out, stderr=self.err)

        self.purge.assert_not_called()
        self.assertIn("playtest_maintenance_lock_unavailable", self.err.getvalue())


class EntrypointAndManifestContractTests(SimpleTestCase):
    def test_entrypoint_is_executable_valid_posix_shell_and_wired_into_dockerfile(self):
        entrypoint = REPO_ROOT / "config" / "entrypoint.sh"
        self.assertTrue(entrypoint.is_file())
        mode = os.stat(entrypoint).st_mode
        self.assertTrue(mode & stat.S_IXUSR, "config/entrypoint.sh must be executable")
        syntax = subprocess.run(["sh", "-n", str(entrypoint)], capture_output=True, text=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        dockerfile = (REPO_ROOT / "Dockerfile").read_text()
        self.assertIn('CMD ["config/entrypoint.sh"]', dockerfile)
        self.assertNotIn("ENTRYPOINT", dockerfile)

    def test_paas_manifests_and_env_example_document_single_container_mode(self):
        railway = (REPO_ROOT / "railway.toml").read_text()
        self.assertIn('builder = "DOCKERFILE"', railway)
        self.assertIn('healthcheckPath = "/healthz/"', railway)
        self.assertIn("PLAYTESTS_AUTO_MIGRATE", railway)
        self.assertIn("PLAYTESTS_EMBEDDED_MAINTENANCE", railway)

        render = (REPO_ROOT / "render.yaml").read_text()
        self.assertIn("healthCheckPath: /healthz/", render)
        self.assertIn("generateValue: true", render)
        self.assertIn("PLAYTESTS_AUTO_MIGRATE", render)
        self.assertIn("PLAYTESTS_EMBEDDED_MAINTENANCE", render)

        env_example = (REPO_ROOT / ".env.example").read_text()
        for key in ("PLAYTESTS_AUTO_MIGRATE", "PLAYTESTS_EMBEDDED_MAINTENANCE", "PLAYTESTS_BUILD_ROOT"):
            self.assertIn(key, env_example)
