from datetime import timedelta
from io import StringIO
import os
from pathlib import Path
import signal
from unittest.mock import call, patch

from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from .management.commands.playtest_maintenance import Command

MODULE = "apps.playtests.management.commands.playtest_maintenance"
ROOT = Path(__file__).resolve().parents[2]


class MaintenanceTests(SimpleTestCase):
    def setUp(self):
        self.out, self.err = StringIO(), StringIO()
        self.purge_patch = patch(f"{MODULE}.retention.purge", return_value={"complete": True})
        self.rebuild_patch = patch(f"{MODULE}.summaries.rebuild", return_value={"next_after": None, "complete": True})
        self.ready_patch = patch(f"{MODULE}.operations.retention_problems", return_value=[])
        self.sessions_patch = patch(f"{MODULE}.clear_expired_sessions")
        self.event_patch = patch(f"{MODULE}.Event")
        self.purge = self.purge_patch.start()
        self.rebuild = self.rebuild_patch.start()
        self.ready = self.ready_patch.start()
        self.sessions = self.sessions_patch.start()
        self.stop = self.event_patch.start().return_value
        self.stop.is_set.return_value = False
        for patcher in (self.purge_patch, self.rebuild_patch, self.ready_patch, self.sessions_patch, self.event_patch):
            self.addCleanup(patcher.stop)

    def run_cycle(self, **options):
        call_command("playtest_maintenance", stdout=self.out, stderr=self.err, **options)

    def test_complete_defaults_and_progressing_purge(self):
        self.run_cycle()
        self.purge.assert_called_once_with(apply=True, limit=25, batch_size=1, time_budget=15)
        self.rebuild.assert_called_once_with(apply=True, limit=100, time_budget=15, after=0)
        self.sessions.assert_called_once_with()
        self.ready.assert_called_once_with()
        self.assertEqual(self.err.getvalue(), "")
        self.purge.reset_mock()
        self.purge.side_effect = [{"complete": False, "progressing": True}, {"complete": True}]
        self.run_cycle()
        self.assertEqual(self.purge.call_count, 2)
        self.assertEqual(self.err.getvalue(), "")
        self.stop.wait.assert_called_with(1)

    def test_progressing_pass_limit_is_bounded_and_readiness_decides(self):
        self.purge.return_value = {"complete": False, "progressing": True}
        self.run_cycle(purge_max_passes=2)
        self.assertEqual(self.purge.call_count, 2)
        self.ready.assert_called_once_with()

    def test_hard_failure_and_exception_back_off_and_fail_once_even_after_recovery(self):
        for failure in ({"complete": False, "progressing": False}, RuntimeError("private details")):
            with self.subTest(failure=type(failure).__name__):
                self.purge.side_effect = [failure, {"complete": True}]
                with self.assertRaises(CommandError):
                    self.run_cycle()
                self.stop.wait.assert_called_with(2)
        self.assertNotIn("private details", self.err.getvalue())
        self.assertEqual(self.ready.call_count, 2)

    def test_summary_cursor_continuation_stops_on_null_complete_or_bound(self):
        for cursors, completes, maximum, expected in (
            ([100, None], [False, False], 5, [0, 100]),
            ([100, 200, 300], [False, False, False], 2, [0, 100]),
            ([0, 5], [False, True], 5, [0, 0]),
        ):
            with self.subTest(cursors=cursors):
                self.rebuild.reset_mock()
                self.rebuild.side_effect = [dict(next_after=c, complete=d) for c, d in zip(cursors, completes)]
                self.run_cycle(summary_max_passes=maximum)
                self.assertEqual([c.kwargs["after"] for c in self.rebuild.call_args_list], expected)

    def test_summary_errors_warn_and_continue_without_failing_readiness(self):
        self.rebuild.side_effect = [
            RuntimeError("private"),
            {"next_after": 10, "complete": False, "failed": [1]},
            {"next_after": None, "complete": False, "failed_total": 1},
        ]
        self.run_cycle()
        self.assertEqual([c.kwargs["after"] for c in self.rebuild.call_args_list], [0, 0, 10])
        self.assertIn("playtest_summary_rebuild_unavailable", self.err.getvalue())
        self.assertIn("playtest_summary_rebuild_failed", self.err.getvalue())
        self.stop.wait.assert_called_with(2)

    def test_readiness_problems_and_database_errors_fail_once(self):
        self.ready.return_value = ["playtest_purge_stale"]
        with self.assertRaises(CommandError):
            self.run_cycle(once=True)
        self.assertIn("playtest_purge_stale", self.err.getvalue())
        self.ready.side_effect = RuntimeError("private")
        with self.assertRaises(CommandError):
            self.run_cycle()
        self.assertNotIn("private", self.err.getvalue())

    def test_loop_survives_failures_and_restores_signal_handlers(self):
        self.purge.side_effect = RuntimeError("private")
        self.rebuild.side_effect = RuntimeError("private")
        self.ready.return_value = ["playtest_purge_stale"]
        # One failed cycle (loop, purge, summary, session cleanup), then the interval wait receives a shutdown signal.
        self.stop.is_set.side_effect = [False, False, False, False, True]
        with (
            patch(f"{MODULE}.signal.signal", return_value=signal.SIG_DFL) as handlers,
            patch(f"{MODULE}.close_old_connections") as close_conns,
        ):
            self.run_cycle(loop=True, purge_max_passes=1, summary_max_passes=1)
        self.assertGreaterEqual(close_conns.call_count, 2)
        self.assertEqual(self.stop.wait.call_args_list, [call(2), call(2), call(3600)])
        for sig in (signal.SIGTERM, signal.SIGINT):
            callback = next(c.args[1] for c in handlers.call_args_list if c.args[0] == sig)
            callback(sig, None)
            handlers.assert_any_call(sig, signal.SIG_DFL)
        self.assertEqual(self.stop.set.call_count, 2)

    def test_environment_defaults_cli_overrides_and_bounds(self):
        with patch.dict(
            os.environ,
            {"PURGE_LIMIT": "30", "PURGE_BATCH_SIZE": "", "SUMMARY_LIMIT": "50", "MAINTENANCE_INTERVAL_SECONDS": "60"},
        ):
            parser = Command().create_parser("manage.py", "playtest_maintenance")
            options = vars(parser.parse_args(["--purge-limit", "40"]))
        self.assertEqual(options["purge_limit"], 40)
        self.assertEqual(options["purge_batch_size"], 1)
        self.assertEqual(options["limit"], 50)
        self.assertEqual(options["interval_seconds"], 60)
        alias_options = vars(
            Command()
            .create_parser("manage.py", "playtest_maintenance")
            .parse_args(["--summary-limit", "75", "--summary-time-budget", "22.5"])
        )
        self.assertEqual(alias_options["limit"], 75)
        self.assertEqual(alias_options["time_budget"], 22.5)
        with (
            patch.dict(os.environ, {"PURGE_LIMIT": "not-an-int"}),
            self.assertRaisesRegex(CommandError, "PURGE_LIMIT: expected int"),
        ):
            call_command("playtest_maintenance", stdout=StringIO(), stderr=StringIO())
        for options in (
            {"purge_limit": 0},
            {"purge_batch_size": 11},
            {"limit": 1001},
            {"time_budget": float("nan")},
            {"purge_time_budget": 0},
            {"purge_max_passes": 0},
            {"summary_max_passes": 1001},
            {"interval_seconds": float("inf")},
        ):
            with self.subTest(options=options), self.assertRaises(CommandError):
                self.run_cycle(**options)

    def test_deployment_and_cron_use_shared_command(self):
        compose = (ROOT / "docker-compose.yml").read_text()
        self.assertIn('command: ["python", "manage.py", "playtest_maintenance", "--loop"]', compose)
        self.assertIn("${PLAYTEST_LAB_IMAGE:-playtest-lab}:${PLAYTEST_LAB_IMAGE_TAG:-local}", compose)
        cron = (ROOT / "deploy/README.md").read_text().split("```cron\n", 1)[1].split("\n```", 1)[0]
        self.assertEqual(
            cron.strip(), "15 * * * * cd /srv/playtest-lab && .venv/bin/python manage.py playtest_maintenance --once"
        )


class MaintenanceSessionCleanupTests(TransactionTestCase):
    @override_settings(PLAYTESTS_CLOUD_ENABLED=False, MAINTENANCE_MAX_AGE_MINUTES=0)
    def test_clears_expired_sessions_even_when_cloud_disabled(self):
        now = timezone.now()
        Session.objects.create(session_key="expired-session-1", expire_date=now - timedelta(hours=1))
        Session.objects.create(session_key="active-session-1", expire_date=now + timedelta(hours=1))
        call_command("playtest_maintenance", once=True, stdout=StringIO(), stderr=StringIO())
        self.assertEqual(list(Session.objects.values_list("pk", flat=True)), ["active-session-1"])
