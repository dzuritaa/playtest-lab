"""Audited operator purge of a round, run or tester before expiry."""

from io import StringIO
import json
import uuid

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from apps.core.models import MaintenanceHeartbeat

from .ingestion import receive_batch
from .models import (
    PlaytestBudget,
    PlaytestDecision,
    PlaytestOperatorPurge,
    PlaytestRun,
    PlaytestTester,
)
from .retention import PurgeRefused, operator_purge
from .test_ingestion import FIXTURES
from .tests import LabFixture

WRITES = ("INSERT", "UPDATE", "DELETE")


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class OperatorPurgeTests(LabFixture):
    def setUp(self):
        from datetime import timedelta

        from django.utils import timezone

        self.round.opened_at = timezone.now() - timedelta(days=1)
        self.round.closes_at = timezone.now() + timedelta(days=5)
        self.round.collection_paused = False
        self.round.save()
        self.body = json.loads((FIXTURES / "new-run.json").read_text())
        self.body.update(
            collection_id=str(self.round.collection_id),
            round_id=str(self.round.pk),
            build_id=str(self.build.pk),
            comment={"comment_id": str(uuid.uuid4()), "text": "Fake run from a flooding script."},
        )
        self.receipt, _ = receive_batch(self.body)
        self.run = self.receipt.run
        self.note = PlaytestDecision.objects.create(
            round=self.round,
            evidence_run=self.run,
            question="Do players explore?",
            evidence_summary="Some exploration.",
            limitations="Small sample.",
            decision="Keep the route.",
            follow_up_plan="Repeat.",
        )

    def another_run(self, tester_id=None):
        body = {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
        body.pop("comment")
        if tester_id:
            body["tester_id"] = tester_id
        return receive_batch(body)[0].run

    def test_dry_run_is_default_and_writes_nothing(self):
        with CaptureQueriesContext(connection) as captured:
            result = operator_purge(reason="fabricated_data", run_pk=self.run.pk)
        writes = [q["sql"] for q in captured if q["sql"].lstrip().split()[0].upper() in WRITES]
        self.assertEqual(writes, [])
        self.assertEqual((result["mode"], result["would_delete_runs"], result["deleted_runs"]), ("dry_run", 1, 0))
        self.assertGreater(result["would_release_bytes"], 0)
        self.assertTrue(PlaytestRun.objects.filter(pk=self.run.pk).exists())
        self.assertFalse(PlaytestOperatorPurge.objects.exists())

    def test_apply_requires_an_active_operator_account(self):
        for user in (None, self.reviewer):
            with self.subTest(user=user), self.assertRaises(PurgeRefused) as refused:
                operator_purge(reason="fabricated_data", run_pk=self.run.pk, operator=user, apply=True)
            self.assertEqual(refused.exception.code, "operator_required")
        self.assertTrue(PlaytestRun.objects.filter(pk=self.run.pk).exists())

    def test_run_purge_releases_quota_keeps_decision_and_writes_an_audit_without_player_data(self):
        budget = PlaytestBudget.objects.get(project=self.lab)
        daily = (budget.daily_events, budget.daily_bytes)
        retained = (budget.retained_events, budget.retained_bytes)
        result = operator_purge(reason="fabricated_data", run_pk=self.run.pk, operator=self.operator, apply=True)
        self.assertEqual((result["deleted_runs"], result["deleted_comments"]), (1, 1))
        self.assertEqual((result["released_events"], result["released_bytes"]), retained)
        self.assertEqual(result["rounds_still_collecting"], 1)
        budget.refresh_from_db()
        self.assertEqual((budget.retained_events, budget.retained_bytes), (0, 0))
        self.assertEqual((budget.daily_events, budget.daily_bytes), daily, "daily admission is never refunded")
        self.assertFalse(PlaytestTester.objects.exists())
        self.note.refresh_from_db()
        self.assertIsNone(self.note.evidence_run_id)
        self.assertEqual(self.note.decision, "Keep the route.")
        audit = PlaytestOperatorPurge.objects.get()
        self.assertEqual(result["audit_ids"], [audit.pk])
        self.assertEqual(
            (audit.operator, audit.operator_username, audit.reason, audit.scope, audit.project, audit.round),
            (self.operator, "operator", "fabricated_data", "run", self.lab, self.round),
        )
        self.assertEqual((audit.deleted_runs, audit.deleted_events, audit.deleted_comments), (1, 5, 1))
        self.assertEqual(audit.released_bytes, retained[1])
        self.assertIsNotNone(audit.completed_at)
        stored = json.dumps(list(PlaytestOperatorPurge.objects.values()), default=str)
        for identifier in (self.body["tester_id"], self.body["run_id"], self.body["session_id"]):
            self.assertNotIn(identifier, stored)
        # Scheduled purge state is untouched.
        self.assertFalse(MaintenanceHeartbeat.objects.exists())

    @override_settings(PLAYTESTS_INGESTION_LIMITS={"max_project_retained_events": 5})
    def test_released_quota_lets_genuine_players_upload_again(self):
        flooded = {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
        flooded.pop("comment")
        response = self.client.post("/api/playtests/v1/batches/", json.dumps(flooded), content_type="application/json")
        self.assertEqual(response.status_code, 429)
        operator_purge(reason="quota_flooding", run_pk=self.run.pk, operator=self.operator, apply=True)
        response = self.client.post("/api/playtests/v1/batches/", json.dumps(flooded), content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)

    def test_round_purge_requires_a_closed_or_revoked_window(self):
        other = self.another_run()
        with self.assertRaises(PurgeRefused) as refused:
            operator_purge(reason="operator_error", round_id=self.round.pk, operator=self.operator, apply=True)
        self.assertEqual(refused.exception.code, "round_still_collecting")
        self.round.revoke()
        result = operator_purge(
            reason="operator_error", round_id=self.round.pk, operator=self.operator, apply=True, batch_size=1
        )
        self.assertEqual((result["deleted_runs"], result["rounds_still_collecting"]), (2, 0))
        self.assertFalse(PlaytestRun.objects.filter(pk__in=[self.run.pk, other.pk]).exists())
        audit = PlaytestOperatorPurge.objects.get()
        self.assertEqual((audit.scope, audit.round, audit.deleted_runs), ("round", self.round, 2))

    def test_tester_purge_removes_only_that_testers_runs_and_tester_row(self):
        mine = self.another_run()
        theirs = self.another_run(tester_id=str(uuid.uuid4()))
        result = operator_purge(
            reason="player_request", tester_id=uuid.UUID(self.body["tester_id"]), operator=self.operator, apply=True
        )
        self.assertEqual(result["deleted_runs"], 2)
        self.assertFalse(PlaytestRun.objects.filter(pk__in=[self.run.pk, mine.pk]).exists())
        self.assertTrue(PlaytestRun.objects.filter(pk=theirs.pk).exists())
        self.assertFalse(PlaytestTester.objects.filter(client_id=self.body["tester_id"]).exists())
        self.assertEqual(PlaytestOperatorPurge.objects.get().round, None)
        with self.assertRaises(PurgeRefused) as refused:
            operator_purge(reason="player_request", tester_id=uuid.UUID(self.body["tester_id"]))
        self.assertEqual(refused.exception.code, "tester_not_found")

    def test_accounting_mismatch_stops_and_keeps_partial_audit(self):
        self.another_run()
        PlaytestBudget.objects.filter(project=self.lab).update(retained_bytes=1)
        self.round.revoke()
        with self.assertRaises(PurgeRefused) as refused:
            operator_purge(reason="fabricated_data", round_id=self.round.pk, operator=self.operator, apply=True)
        self.assertEqual(refused.exception.code, "accounting_mismatch")
        audit = PlaytestOperatorPurge.objects.get()
        self.assertEqual((audit.deleted_runs, audit.completed_at), (0, None))
        self.assertEqual(PlaytestRun.objects.count(), 2)

    def test_cli_dry_run_apply_and_refusals(self):
        output = StringIO()
        call_command(
            "purge_playtest_telemetry", "--run", str(self.run.pk), "--reason", "fabricated_data", stdout=output
        )
        self.assertEqual(json.loads(output.getvalue())["would_delete_runs"], 1)
        self.assertTrue(PlaytestRun.objects.filter(pk=self.run.pk).exists())
        with self.assertRaisesMessage(CommandError, "operator_required"):
            call_command("purge_playtest_telemetry", run=self.run.pk, reason="fabricated_data", apply=True)
        get_user_model().objects.filter(pk=self.operator.pk).update(is_active=False)
        with self.assertRaisesMessage(CommandError, "operator_required"):
            call_command(
                "purge_playtest_telemetry", run=self.run.pk, reason="fabricated_data", operator="operator", apply=True
            )
        get_user_model().objects.filter(pk=self.operator.pk).update(is_active=True)
        with self.assertRaises(CommandError):
            call_command("purge_playtest_telemetry", "--run", str(self.run.pk), "--reason", "because")
        with self.assertRaisesMessage(CommandError, "round_still_collecting"):
            call_command("purge_playtest_telemetry", round=self.round.pk, reason="operator_error")
        output = StringIO()
        call_command(
            "purge_playtest_telemetry",
            "--run",
            str(self.run.pk),
            "--reason",
            "player_request",
            "--operator",
            "operator",
            "--apply",
            stdout=output,
        )
        self.assertEqual(json.loads(output.getvalue())["deleted_runs"], 1)
        self.assertEqual(PlaytestOperatorPurge.objects.get().reason, "player_request")
