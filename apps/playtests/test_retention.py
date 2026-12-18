from datetime import UTC, datetime, timedelta
from io import StringIO
import json
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.utils import timezone

from apps.core.models import MaintenanceHeartbeat

from .ingestion import receive_batch, six_months_after
from .models import (
    PlaytestBudget,
    PlaytestDecision,
    PlaytestEvent,
    PlaytestReceipt,
    PlaytestRun,
    PlaytestTester,
)
from .retention import purge, retention_expiry
from .test_ingestion import FIXTURES
from .tests import LabFixture


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True, MAINTENANCE_MAX_AGE_MINUTES=0)
class RetentionTests(LabFixture):
    def setUp(self):
        self.first = datetime(2024, 8, 31, 12, tzinfo=UTC)
        self.deadline = six_months_after(self.first)
        self.round.opened_at = self.first - timedelta(days=1)
        self.round.closes_at = self.first + timedelta(days=10)
        self.round.collection_paused = False
        self.round.save()
        self.body = json.loads((FIXTURES / "new-run.json").read_text())
        self.body.update(
            collection_id=str(self.round.collection_id), round_id=str(self.round.pk), build_id=str(self.build.pk)
        )
        with patch("apps.playtests.ingestion.timezone.now", return_value=self.first):
            self.receipt = receive_batch(self.body).receipt
        self.run = self.receipt.run

    def test_expired_run_is_physically_removed(self):
        result = purge(apply=True, now=self.deadline)
        self.assertEqual(result["deleted_runs"], 1)
        self.assertFalse(PlaytestRun.objects.exists())
        self.assertFalse(PlaytestEvent.objects.exists())
        self.assertFalse(PlaytestTester.objects.exists())

    def test_expiry_aliases_share_month_end_clamping_in_utc(self):
        self.assertIs(retention_expiry, six_months_after)
        for year, expected_day in ((2023, 29), (2024, 28)):
            first = datetime(year, 8, 31, 12, tzinfo=UTC)
            self.assertEqual(retention_expiry(first), datetime(year + 1, 2, expected_day, 12, tzinfo=UTC))

    def test_boundary_is_calendar_months_and_not_a_fixed_day_count(self):
        self.assertEqual(self.deadline, datetime(2025, 2, 28, 12, tzinfo=UTC))
        self.assertEqual(
            six_months_after(datetime(2023, 8, 31, 12, tzinfo=UTC)),
            datetime(2024, 2, 29, 12, tzinfo=UTC),
        )
        self.assertEqual(purge(apply=True, now=self.deadline - timedelta(microseconds=1))["deleted_runs"], 0)
        self.assertEqual(purge(apply=True, now=self.deadline)["deleted_runs"], 1)

    def test_dry_run_has_no_data_writes_or_heartbeat(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as captured:
            result = purge(now=self.deadline)
        writes = [
            query["sql"]
            for query in captured
            if query["sql"].lstrip().split()[0].upper() in ("INSERT", "UPDATE", "DELETE", "ALTER", "CREATE")
        ]
        self.assertEqual(writes, [])
        self.assertEqual(result["would_delete_runs"], 1)
        self.assertEqual(result["deleted_runs"], 0)
        self.assertTrue(PlaytestRun.objects.exists())
        self.assertFalse(MaintenanceHeartbeat.objects.exists())

    def test_notes_survive_and_exact_retained_budget_is_released_but_not_daily(self):
        import uuid

        from .replay import canonical

        body = {
            **self.body,
            "batch_id": str(uuid.uuid4()),
            "comment": {"comment_id": str(uuid.uuid4()), "text": "Observación sintética de retención."},
        }
        with patch("apps.playtests.ingestion.timezone.now", return_value=self.first + timedelta(seconds=1)):
            receive_batch(body)
            note = PlaytestDecision.objects.create(
                round=self.round,
                evidence_run=self.run,
                question="¿Qué usan?",
                evidence_summary="Observación general.",
                limitations="Datos sintéticos.",
                decision="Ensayar una mejora.",
                follow_up_plan="Repetir el recorrido.",
            )
        budget = PlaytestBudget.objects.get(project=self.lab)
        daily = budget.daily_events, budget.daily_bytes
        original = budget.retained_bytes
        expected = (
            sum(self.run.events.values_list("size_bytes", flat=True))
            + sum(self.run.receipts.values_list("metadata_bytes", flat=True))
            + len(canonical(body["comment"]))
        )
        self.assertEqual(original, expected)
        result = purge(apply=True, now=self.deadline)
        self.assertEqual(result["released_bytes"], original)
        self.assertEqual(result["deleted_comments"], 1)
        budget.refresh_from_db()
        self.assertEqual((budget.retained_events, budget.retained_bytes), (0, 0))
        self.assertEqual((budget.daily_events, budget.daily_bytes), daily)
        note.refresh_from_db()
        self.assertIsNone(note.evidence_run_id)
        self.assertTrue(note.evidence_attached)
        self.assertEqual(note.decision, "Ensayar una mejora.")
        self.assertEqual(purge(apply=True, now=self.deadline + timedelta(seconds=1))["deleted_runs"], 0)

    def test_live_run_and_shared_tester_remain_and_limit_is_resumable(self):
        import uuid

        body = {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
        with patch("apps.playtests.ingestion.timezone.now", return_value=self.first + timedelta(days=1)):
            other = receive_batch(body).receipt
        before = PlaytestBudget.objects.get(project=self.lab).retained_bytes
        result = purge(apply=True, limit=1, now=self.deadline)
        self.assertEqual(result["deleted_runs"], 1)
        self.assertTrue(PlaytestRun.objects.filter(pk=other.run_id).exists())
        self.assertEqual(PlaytestTester.objects.count(), 1)
        self.assertLess(PlaytestBudget.objects.get(project=self.lab).retained_bytes, before)
        purge(apply=True, now=other.run.expires_at)
        self.assertFalse(PlaytestTester.objects.exists())

    def test_late_retry_after_physical_purge_never_recreates_run_or_rate_key(self):
        from .models import PlaytestRateWindow

        purge(apply=True, now=self.deadline)
        with patch("django.utils.timezone.now", return_value=self.deadline):
            response = self.client.post(
                "/api/playtests/v1/batches/", json.dumps(self.body), content_type="application/json"
            )
        self.assertEqual(response.status_code, 410)
        self.assertFalse(PlaytestRun.objects.exists())
        self.assertFalse(PlaytestReceipt.objects.exists())
        self.assertFalse(PlaytestTester.objects.exists())
        self.assertFalse(PlaytestRateWindow.objects.filter(pk__startswith="run:").exists())

    def test_unsafe_open_window_is_not_purged_and_is_reported(self):
        # A manually corrupted/shortened expiry must not remove the only
        # expired-run guard while this collection could still accept uploads.
        PlaytestRun.objects.filter(pk=self.run.pk).update(expires_at=self.first)
        result = purge(apply=True, now=self.first + timedelta(hours=1))
        self.assertEqual(result["blocked_runs"], 1)
        self.assertFalse(result["complete"])
        self.assertTrue(PlaytestRun.objects.exists())

    def test_deletion_failure_rolls_back_batch_and_records_only_stable_code(self):
        from django.db.models.signals import pre_delete

        budget = PlaytestBudget.objects.get(project=self.lab)
        original = budget.retained_bytes

        def fail(**kwargs):
            raise RuntimeError(self.body["tester_id"])

        pre_delete.connect(fail, sender=PlaytestRun, weak=False)
        try:
            result = purge(apply=True, now=self.deadline)
        finally:
            pre_delete.disconnect(fail, sender=PlaytestRun)
        self.assertEqual(result["failed_batches"], 1)
        self.assertEqual(result["failure_codes"], ["purge_batch_failed"])
        self.assertNotIn(self.body["tester_id"], json.dumps(result))
        budget.refresh_from_db()
        self.assertEqual(budget.retained_bytes, original)
        self.assertEqual(PlaytestEvent.objects.count(), 5)
        self.assertIn("purge_batch_failed", MaintenanceHeartbeat.objects.get(name="purge_playtests").last_failures)

    def test_budget_mismatch_fails_closed_then_explicit_reconciliation_repairs_it(self):
        from .retention import reconcile

        original = PlaytestBudget.objects.get(project=self.lab).retained_bytes
        PlaytestBudget.objects.filter(project=self.lab).update(retained_bytes=0)
        result = purge(apply=True, now=self.deadline)
        self.assertEqual(result["failure_codes"], ["accounting_mismatch"])
        self.assertEqual(PlaytestEvent.objects.count(), 5)
        dry = reconcile(self.lab.pk)
        self.assertEqual(dry["expected"]["bytes"], original)
        self.assertEqual(PlaytestBudget.objects.get(project=self.lab).retained_bytes, 0)
        reconcile(self.lab.pk, apply=True)
        self.assertEqual(PlaytestBudget.objects.get(project=self.lab).retained_bytes, original)
        self.assertEqual(purge(apply=True, now=self.deadline)["deleted_runs"], 1)

    def test_reconcile_cli_dry_run_apply_and_error_handling(self):
        import uuid

        budget = PlaytestBudget.objects.get(project=self.lab)
        original_events, original_bytes = budget.retained_events, budget.retained_bytes
        daily = (budget.daily_events, budget.daily_bytes)
        PlaytestBudget.objects.filter(project=self.lab).update(retained_events=0, retained_bytes=0)

        dry_output = StringIO()
        call_command("reconcile_playtest_budget", project=str(self.lab.pk), stdout=dry_output)
        dry_data = json.loads(dry_output.getvalue())
        self.assertEqual(dry_data["mode"], "dry_run")
        self.assertEqual(dry_data["before"], {"events": 0, "bytes": 0})
        self.assertEqual(dry_data["expected"], {"events": original_events, "bytes": original_bytes})
        self.assertFalse(dry_data["daily_counters_changed"])
        budget.refresh_from_db()
        self.assertEqual((budget.retained_events, budget.retained_bytes), (0, 0))

        apply_output = StringIO()
        call_command("reconcile_playtest_budget", project=str(self.lab.pk), apply=True, stdout=apply_output)
        apply_data = json.loads(apply_output.getvalue())
        self.assertEqual(apply_data["mode"], "apply")
        budget.refresh_from_db()
        self.assertEqual((budget.retained_events, budget.retained_bytes), (original_events, original_bytes))
        self.assertEqual((budget.daily_events, budget.daily_bytes), daily)

        with self.assertRaises(CommandError):
            call_command("reconcile_playtest_budget", project="not-a-uuid", stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("reconcile_playtest_budget", project=str(uuid.uuid4()), stdout=StringIO())

    def test_cli_defaults_to_simulation_supports_json_and_rejects_invalid_limits(self):
        output = StringIO()
        call_command("purge_playtests", stdout=output)
        self.assertEqual(json.loads(output.getvalue())["mode"], "dry_run")
        self.assertTrue(PlaytestRun.objects.exists())
        self.assertFalse(MaintenanceHeartbeat.objects.exists())
        for options in ({"limit": 0}, {"batch_size": 11}, {"time_budget": 121}):
            with self.subTest(options=options), self.assertRaises(CommandError):
                call_command("purge_playtests", stdout=StringIO(), **options)
        call_command("purge_playtests", apply=True, stdout=StringIO())
        self.assertFalse(PlaytestRun.objects.exists())

    def test_scheduled_limit_exits_3_when_progressing_and_1_on_failure(self):
        import uuid

        body = {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
        with patch("apps.playtests.ingestion.timezone.now", return_value=self.first):
            receive_batch(body)
        output = StringIO()
        with self.assertRaises(CommandError) as progressing:
            call_command("purge_playtests", apply=True, limit=1, stdout=output)
        self.assertEqual(progressing.exception.returncode, 3)
        result = json.loads(output.getvalue())
        self.assertEqual(result["deleted_runs"], 1)
        self.assertEqual(result["expired_remaining"], 1)
        self.assertTrue(result["progressing"])

        # Hard failure (e.g. accounting mismatch) exits 1, distinct from progressing exit 3.
        PlaytestBudget.objects.filter(project=self.lab).update(retained_bytes=0)
        with self.assertRaises(CommandError) as failed:
            call_command("purge_playtests", apply=True, limit=1, stdout=StringIO())
        self.assertEqual(failed.exception.returncode, 1)

        from .retention import reconcile

        reconcile(self.lab.pk, apply=True)
        call_command("purge_playtests", apply=True, limit=1, stdout=StringIO())
        self.assertFalse(PlaytestRun.objects.exists())

    def test_resume_and_retry_do_not_extend_expiry(self):
        body = json.loads((FIXTURES / "resumed-run.json").read_text())
        body.update(
            collection_id=str(self.round.collection_id), round_id=str(self.round.pk), build_id=str(self.build.pk)
        )
        with patch("apps.playtests.ingestion.timezone.now", return_value=self.first + timedelta(days=1)):
            receive_batch(body)
            accepted = receive_batch(self.body)
            prior, created = accepted.receipt, accepted.created
        self.assertFalse(created)
        self.assertEqual(prior.run.expires_at, self.deadline)
        self.run.refresh_from_db()
        self.assertEqual(self.run.sessions.count(), 2)
        self.assertEqual(purge(apply=True, now=self.deadline)["deleted_sessions"], 2)

    def test_expired_operational_rows_are_bounded_and_dry_run_keeps_them(self):
        from .models import PlaytestRateWindow, PlaytestTrafficHour

        PlaytestTrafficHour.objects.create(hour=self.deadline - timedelta(days=15))
        PlaytestRateWindow.objects.create(
            key="expired-operation",
            window_started_at=self.first,
            refilled_at=self.first,
            expires_at=self.first + timedelta(minutes=2),
        )
        purge(now=self.deadline)
        self.assertTrue(PlaytestTrafficHour.objects.exists())
        self.assertTrue(PlaytestRateWindow.objects.exists())
        purge(apply=True, now=self.deadline)
        self.assertFalse(PlaytestTrafficHour.objects.exists())
        self.assertFalse(PlaytestRateWindow.objects.exists())

    def test_rate_window_purge_rechecks_expiry_predicate_on_delete(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from .models import PlaytestRateWindow

        PlaytestRateWindow.objects.create(
            key="expired-guarded",
            window_started_at=self.first,
            refilled_at=self.first,
            expires_at=self.first + timedelta(minutes=2),
        )
        with CaptureQueriesContext(connection) as captured:
            result = purge(apply=True, now=self.deadline)
        self.assertEqual(result["deleted_rate_windows"], 1)
        rate_deletes = [
            q["sql"]
            for q in captured
            if "DELETE" in q["sql"].upper() and "playtests_playtestratewindow" in q["sql"].lower()
        ]
        self.assertTrue(any("expires_at" in sql.lower() for sql in rate_deletes), rate_deletes)

    def test_receipt_database_default_accepts_an_older_writer(self):
        import uuid

        from django.db import connection

        receipt_id, batch_id = uuid.uuid4(), uuid.uuid4()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO playtests_playtestreceipt (id,project_id,run_id,batch_id,content_hash,accepted_events,accepted_comment,received_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                [receipt_id.hex, self.lab.pk.hex, self.run.pk, batch_id.hex, "legacy-writer", 0, False, timezone.now()],
            )
        self.assertEqual(PlaytestReceipt.objects.get(pk=receipt_id).metadata_bytes, 256)


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True, MAINTENANCE_MAX_AGE_MINUTES=0)
class PurgeIsolationTests(LabFixture):
    """A failing or blocked project never holds back purge of the others; readiness still fails."""

    setUp = RetentionTests.setUp

    def other_project_run(self, *, expires_at, open_round=False):
        from .models import PlaytestRound, PlaytestTester
        from .tests import create_build

        build = create_build(project=self.other_lab, label="Other", source_revision="other")
        opened = expires_at - timedelta(days=1) if open_round else self.first - timedelta(days=1)
        round_ = PlaytestRound.objects.create(
            build=build,
            label="Other round",
            question="Isolated?",
            opened_at=opened,
            closes_at=opened + timedelta(days=10),
        )
        tester = PlaytestTester.objects.create(round=round_, client_id="00000000-0000-4000-8000-0000000000a1")
        return PlaytestRun.objects.create(
            project=self.other_lab,
            round=round_,
            tester=tester,
            client_id="00000000-0000-4000-8000-0000000000a2",
            coverage="partial",
            first_received_at=self.first,
            expires_at=expires_at,
        )

    def test_failing_project_does_not_stop_purge_of_other_projects(self):
        from .operations import retention_problems

        # The failing project's run expires first and fills the whole limit on its own.
        PlaytestBudget.objects.filter(project=self.lab).update(retained_bytes=0)
        other = self.other_project_run(expires_at=self.deadline + timedelta(seconds=1))
        now = self.deadline + timedelta(hours=1)
        for _pass in range(2):
            with self.assertLogs("apps.playtests.retention", "WARNING") as logs:
                result = purge(apply=True, limit=1, now=now)
            self.assertEqual(
                logs.output, ["WARNING:apps.playtests.retention:playtest_purge_batch_failed type=AccountingMismatch"]
            )
            self.assertEqual(result["failure_codes"], ["accounting_mismatch"])
            self.assertFalse(result["complete"])
        self.assertFalse(PlaytestRun.objects.filter(pk=other.pk).exists())
        self.assertTrue(PlaytestRun.objects.filter(pk=self.run.pk).exists())
        self.assertIn("accounting_mismatch", MaintenanceHeartbeat.objects.get(name="purge_playtests").last_failures)
        self.assertIn("playtest_purge_failed", retention_problems(now=now, max_age=60))

    def test_blocked_runs_never_occupy_the_batch_of_other_projects(self):
        from .operations import retention_problems

        # An expired run whose round still accepts uploads must stay, and is reported.
        blocked = self.other_project_run(expires_at=self.deadline - timedelta(days=1), open_round=True)
        result = purge(apply=True, limit=1, now=self.deadline)
        self.assertEqual((result["deleted_runs"], result["blocked_runs"]), (1, 1))
        self.assertFalse(PlaytestRun.objects.filter(pk=self.run.pk).exists())
        self.assertTrue(PlaytestRun.objects.filter(pk=blocked.pk).exists())
        self.assertFalse(result["complete"])
        self.assertEqual(MaintenanceHeartbeat.objects.get(name="purge_playtests").last_failures, "blocked_runs")
        self.assertIn("playtest_purge_failed", retention_problems(now=self.deadline, max_age=60))

    def test_dry_run_pages_past_failing_projects_without_writes(self):
        self.other_project_run(expires_at=self.deadline + timedelta(seconds=1))
        result = purge(limit=1, now=self.deadline + timedelta(hours=1))
        self.assertEqual((result["selected_runs"], result["would_delete_runs"]), (1, 1))
        self.assertFalse(MaintenanceHeartbeat.objects.exists())
