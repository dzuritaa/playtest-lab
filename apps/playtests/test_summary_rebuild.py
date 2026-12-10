"""Summary rebuild lifecycle: permanent failures, cursor scans, retries and status."""

from io import StringIO
import json
from unittest.mock import patch
import uuid

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from . import replay as replay_lib
from .adapters import descriptor
from .errors import ContractViolation
from .ingestion import receive_batch
from .models import PlaytestEvent, PlaytestRun, PlaytestTester
from .operations import format_prometheus, snapshot
from .summaries import failed_rebuilds, pending_rebuild, rebuild
from .test_ingestion_incremental import STREAMS, IncrementalTestCase, load_stream


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class RebuildLifecycleTests(IncrementalTestCase):
    def setUp(self):
        self.envelope, self.items = load_stream(STREAMS["awakening-1-resumed"][1])
        self.round_ = self.collection("awakening-1", "alignment-1")

    def stale_run(self, *, broken=False):
        """A stored run whose summary is pending; ``broken`` stores a stream replay rejects."""
        envelope = {**self.envelope, "run_id": str(uuid.uuid4())}
        receipt = receive_batch(self.batch(envelope, self.round_, self.items[:5])).receipt
        run = receipt.run
        if broken:
            # Schema-valid events whose order breaks a cross-event invariant (game month goes back).
            event = run.events.get(sequence=3)
            event.payload = {**event.payload, "game_month": 99}
            event.save(update_fields=["payload"])
            with self.assertRaises(ContractViolation) as raised:
                replay_lib.replay("awakening-1", replay_lib.stored_items(run, 100), run.coverage)
            self.violation = raised.exception.code
        PlaytestRun.objects.filter(pk=run.pk).update(summary={}, summary_version="")
        return run

    def test_failing_runs_before_healthy_ones_cannot_starve_scheduled_passes(self):
        # Reproduces the round-4 starvation: the scheduled loop repeats the same call from pk 0.
        failing = [self.stale_run(broken=True) for _ in range(4)]
        healthy = [self.stale_run() for _ in range(3)]
        rebuilt = 0
        for _pass in range(4):
            result = rebuild(apply=True, limit=2)
            rebuilt += result["rebuilt"]
        self.assertEqual(rebuilt, 3)
        for run in healthy:
            run.refresh_from_db()
            self.assertTrue(run.summary)
            self.assertIsNone(run.rebuild_failed_at)
        for run in failing:
            run.refresh_from_db()
            self.assertIsNotNone(run.rebuild_failed_at)
            self.assertEqual(run.rebuild_error, f"contract:{self.violation}")
        self.assertEqual((pending_rebuild(), failed_rebuilds()), (0, 4))
        quiet = rebuild(apply=True, limit=2)
        self.assertEqual((quiet["selected"], quiet["next_after"], quiet["complete"]), (0, None, True))
        self.assertEqual((quiet["pending_total"], quiet["failed_total"]), (0, 4))

    def test_cursor_scan_reports_next_after_until_finished(self):
        runs = [self.stale_run(broken=index == 0) for index in range(3)]
        first = rebuild(apply=True, limit=1)
        self.assertEqual((first["failed"], first["marked_failed"]), ([runs[0].pk], [runs[0].pk]))
        self.assertEqual((first["next_after"], first["remaining"], first["complete"]), (runs[0].pk, 2, False))
        second = rebuild(apply=True, limit=1, after=first["next_after"])
        self.assertEqual((second["rebuilt"], second["next_after"]), (1, runs[1].pk))
        last = rebuild(apply=True, limit=1, after=second["next_after"])
        self.assertEqual((last["rebuilt"], last["next_after"], last["remaining"], last["complete"]), (1, None, 0, True))
        dry = rebuild(limit=1, force=True)
        self.assertEqual((dry["mode"], dry["selected"], dry["next_after"]), ("dry_run", 1, runs[1].pk))

    def test_retry_failed_is_explicit_and_success_clears_the_mark(self):
        run = self.stale_run(broken=True)
        rebuild(apply=True)
        run.refresh_from_db()
        self.assertIsNotNone(run.rebuild_failed_at)
        # Corrective change (here: repaired data); scheduled passes still skip the run.
        event = run.events.get(sequence=3)
        event.payload = {**event.payload, "game_month": 0}
        event.save(update_fields=["payload"])
        self.assertEqual(rebuild(apply=True)["selected"], 0)
        self.assertEqual(rebuild(retry_failed=True)["selected"], 1)
        run.refresh_from_db()
        self.assertIsNotNone(run.rebuild_failed_at, "dry-run never clears the mark")
        result = rebuild(apply=True, retry_failed=True)
        self.assertEqual((result["rebuilt"], result["failed"], result["failed_total"]), (1, [], 0))
        run.refresh_from_db()
        self.assertEqual((run.rebuild_failed_at, run.rebuild_error), (None, ""))
        self.assertTrue(run.summary)

    def test_any_exception_is_isolated_per_run_and_logged_by_type_only(self):
        runs = [self.stale_run() for _ in range(2)]
        secret = self.envelope["tester_id"]
        original = replay_lib.replay
        first = [True]

        def explode(adapter, items, coverage):
            if items[0][1]["event_id"] == self.items[0][1]["event_id"] and first and first.pop():
                raise RuntimeError(f"payload {secret}")
            return original(adapter, items, coverage)

        with (
            patch("apps.playtests.replay.replay", side_effect=explode),
            self.assertLogs("apps.playtests.summaries", "WARNING") as logs,
        ):
            result = rebuild(apply=True)
        self.assertEqual(
            (result["failed"], result["marked_failed"], result["rebuilt"]), ([runs[0].pk], [runs[0].pk], 1)
        )
        self.assertEqual(
            logs.output, ["WARNING:apps.playtests.summaries:playtest_summary_rebuild_failed type=RuntimeError"]
        )
        self.assertNotIn(secret, json.dumps(result))
        runs[0].refresh_from_db()
        self.assertEqual(runs[0].rebuild_error, "unexpected_error")

    def test_database_errors_are_transient_and_retried_by_the_next_pass(self):
        run = self.stale_run()
        with (
            patch("apps.playtests.replay.replay", side_effect=DatabaseError("SQL with values")),
            self.assertLogs("apps.playtests.summaries", "WARNING") as logs,
        ):
            result = rebuild(apply=True)
        self.assertEqual((result["failed"], result["marked_failed"], result["complete"]), ([run.pk], [], False))
        self.assertIn("type=DatabaseError", logs.output[0])
        self.assertNotIn("SQL", logs.output[0])
        run.refresh_from_db()
        self.assertIsNone(run.rebuild_failed_at)
        self.assertEqual(rebuild(apply=True)["rebuilt"], 1)

    def test_batch_committed_during_the_replay_is_never_overwritten(self):
        run = self.stale_run()
        extra = self.items[5]
        original = replay_lib.replay

        def concurrent_batch(adapter, items, coverage):
            # Ingestion commits while the rebuild replays outside the project lock.
            envelope = {**self.envelope, "run_id": str(run.client_id)}
            receive_batch(self.batch(envelope, self.round_, [extra]))
            return original(adapter, items, coverage)

        with patch("apps.playtests.replay.replay", side_effect=concurrent_batch):
            result = rebuild(apply=True)
        self.assertEqual((result["rebuilt"], result["changed"], result["failed"]), (0, 1, []))
        run.refresh_from_db()
        self.assertIsNone(run.rebuild_failed_at)
        self.assertEqual(run.events.count(), 6)
        self.assertTrue(run.summary, "ingestion's own full replay stays in place")
        self.assert_matches_full_replay(run)

    def test_event_count_change_without_new_receipt_counts_as_a_change(self):
        run = self.stale_run()
        original = replay_lib.replay

        def lose_event(adapter, items, coverage):
            PlaytestEvent.objects.filter(run=run, sequence=5).delete()
            return original(adapter, items, coverage)

        with patch("apps.playtests.replay.replay", side_effect=lose_event):
            self.assertEqual(rebuild(apply=True)["changed"], 1)

    def test_cli_retry_flag_json_cursor_and_type_only_errors(self):
        self.stale_run(broken=True)
        output = StringIO()
        call_command("rebuild_playtest_summaries", apply=True, stdout=output)
        data = json.loads(output.getvalue())
        self.assertEqual((data["next_after"], data["failed_total"]), (None, 1))
        output = StringIO()
        call_command("rebuild_playtest_summaries", "--apply", "--retry-failed", stdout=output)
        self.assertEqual(json.loads(output.getvalue())["selected"], 1)
        with (
            patch("apps.playtests.management.commands.rebuild_playtest_summaries.rebuild", side_effect=KeyError("x")),
            self.assertLogs("apps.playtests.management.commands.rebuild_playtest_summaries", "ERROR") as logs,
            self.assertRaises(CommandError),
        ):
            call_command("rebuild_playtest_summaries", apply=True, stdout=StringIO())
        self.assertEqual(logs.records[0].getMessage(), "playtest_summary_rebuild_unavailable type=KeyError")

    def test_status_reports_failed_and_pending_as_warnings_only(self):
        from django.utils import timezone

        from apps.core.models import MaintenanceHeartbeat

        self.stale_run(broken=True)
        self.stale_run()
        rebuild(apply=True, limit=1)
        now = timezone.now()
        MaintenanceHeartbeat.objects.create(name="purge_playtests", last_run_at=now, last_success_at=now)
        data = snapshot()
        self.assertEqual((data["summaries_pending_rebuild"], data["summaries_failed_rebuild"]), (1, 1))
        self.assertEqual(data["warnings"], ["summaries_pending_rebuild", "summaries_failed_rebuild"])
        self.assertIn("playtest_summaries_failed_rebuild 1\n", format_prometheus(data))
        self.assertEqual(self.client.get(reverse("readyz")).status_code, 200)
        call_command("playtest_status", check=True, stdout=StringIO())

    def test_operations_view_logs_exception_type_only(self):
        self.client.force_login(self.operator)
        with (
            patch("apps.playtests.operations.snapshot", side_effect=DatabaseError("SELECT secret")),
            self.assertLogs("apps.playtests.review", "ERROR") as logs,
        ):
            response = self.client.get(reverse("playtests:operations"))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(logs.records[0].getMessage(), "playtest_status_unavailable type=DatabaseError")

    def test_store_replay_clears_rebuild_failure_marks(self):
        run = self.stale_run(broken=True)
        rebuild(apply=True)
        run.refresh_from_db()
        self.assertIsNotNone(run.rebuild_failed_at)
        self.assertTrue(run.rebuild_error)

        # Repair the broken event and persist via replay_lib.store_replay directly.
        event = run.events.get(sequence=3)
        event.payload = {**event.payload, "game_month": 0}
        event.save(update_fields=["payload"])
        items = replay_lib.by_sequence(replay_lib.stored_items(run, 100))
        adapter = descriptor(run.round.build.adapter)
        outcome = replay_lib.replay(adapter.name, items, run.coverage)
        replay_lib.store_replay(run, adapter, items, outcome)

        run.refresh_from_db()
        self.assertIsNone(run.rebuild_failed_at)
        self.assertEqual(run.rebuild_error, "")
        self.assertEqual(run.summary_version, adapter.summary_version)
        self.assertEqual((pending_rebuild(), failed_rebuilds()), (0, 0))

    def test_rebuild_queries_use_indexed_columns_without_joins_or_json_comparisons(self):
        self.stale_run(broken=True)
        self.stale_run()
        rebuild(apply=True, limit=1)
        run_indexes = {idx.name for idx in PlaytestRun._meta.indexes}
        tester_indexes = {idx.name for idx in PlaytestTester._meta.indexes}
        self.assertIn("playtest_run_summary_active", run_indexes)
        self.assertIn("playtest_run_summary_failed", run_indexes)
        self.assertIn("playtest_tester_client_id", tester_indexes)
        with CaptureQueriesContext(connection) as captured:
            self.assertEqual(pending_rebuild(), 1)
            self.assertEqual(failed_rebuilds(), 1)
            self.assertEqual(rebuild(apply=False)["selected"], 1)
        for query in captured:
            sql = query["sql"].lower()
            self.assertNotIn("playtests_playtestround", sql)
            self.assertNotIn("playtests_playtestbuild", sql)
            self.assertNotIn('"summary"', sql)
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT indexname FROM pg_indexes WHERE tablename IN ('playtests_playtestrun', 'playtests_playtesttester')"
                )
                pg_indexes = {row[0] for row in cursor.fetchall()}
            self.assertTrue(
                {"playtest_run_summary_active", "playtest_run_summary_failed", "playtest_tester_client_id"}.issubset(
                    pg_indexes
                )
            )
