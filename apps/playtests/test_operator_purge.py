"""Audited operator purge of a round, run or tester before expiry."""

from datetime import timedelta
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.db.models.query import QuerySet
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.core.models import MaintenanceHeartbeat
from apps.registry.models import Project, Studio

from .ingestion import receive_batch
from .models import (
    PlaytestBudget,
    PlaytestDecision,
    PlaytestErasure,
    PlaytestOperatorPurge,
    PlaytestProject,
    PlaytestRound,
    PlaytestRun,
    PlaytestTester,
)
from .retention import PurgeRefused, apply_erasures, export_erasures, operator_purge, purge, tester_erasure_hash
from .test_ingestion import FIXTURES
from .tests import LabFixture, create_build, healthy_purge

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
        self.receipt = receive_batch(self.body).receipt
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
        return receive_batch(body).receipt.run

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
        heartbeat = MaintenanceHeartbeat.objects.values().get()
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
        self.assertEqual(MaintenanceHeartbeat.objects.values().get(), heartbeat)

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
            "fabricated_data",
            "--operator",
            "operator",
            "--apply",
            stdout=output,
        )
        self.assertEqual(json.loads(output.getvalue())["deleted_runs"], 1)
        self.assertEqual(PlaytestOperatorPurge.objects.get().reason, "fabricated_data")

    def test_tester_purge_writes_hash_only_erasure_ledger_and_survives_simulated_restore(self):
        tester_uuid = uuid.UUID(self.body["tester_id"])
        expected_hash = tester_erasure_hash(self.round.pk, tester_uuid)
        other_run = self.another_run(tester_id=str(uuid.uuid4()))

        result = operator_purge(reason="player_request", tester_id=tester_uuid, operator=self.operator, apply=True)
        self.assertEqual((result["deleted_runs"], result["erasure_entries"]), (1, 1))
        entry = PlaytestErasure.objects.get()
        self.assertEqual(
            (entry.round_id, entry.tester_hash, entry.reason), (self.round.pk, expected_hash, "player_request")
        )
        self.assertGreaterEqual(entry.expires_at, self.run.expires_at)

        with TemporaryDirectory() as folder:
            ledger_path = Path(folder) / "erasures.json"
            call_command("playtest_erasures", "export", "--output", str(ledger_path))
            raw_export = ledger_path.read_text(encoding="utf-8")
            self.assertNotIn(str(tester_uuid), raw_export)
            self.assertIn(expected_hash, raw_export)

            # Simulate restoring an older backup taken before the erasure: ledger absent, purged run back.
            PlaytestErasure.objects.all().delete()
            restored_body = {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
            restored_run = receive_batch(restored_body).receipt.run
            self.assertTrue(PlaytestRun.objects.filter(pk=restored_run.pk).exists())

            # Dry-run writes nothing.
            dry_out = StringIO()
            call_command("playtest_erasures", "apply", "--input", str(ledger_path), "--dry-run", stdout=dry_out)
            dry = json.loads(dry_out.getvalue())
            self.assertEqual((dry["mode"], dry["would_import_entries"], dry["would_delete_runs"]), ("dry_run", 1, 1))
            self.assertEqual(dry["active_entries"], 1)
            self.assertFalse(PlaytestErasure.objects.exists())
            self.assertTrue(PlaytestRun.objects.filter(pk=restored_run.pk).exists())

            # Apply imports ledger and physically deletes the restored run, preserving other testers.
            apply_out = StringIO()
            call_command("playtest_erasures", "apply", "--input", str(ledger_path), stdout=apply_out)
            applied = json.loads(apply_out.getvalue())
            self.assertTrue(applied["complete"])
            self.assertEqual((applied["imported_entries"], applied["deleted_runs"]), (1, 1))
            self.assertFalse(PlaytestRun.objects.filter(pk=restored_run.pk).exists())
            self.assertFalse(PlaytestTester.objects.filter(client_id=tester_uuid).exists())
            self.assertTrue(PlaytestRun.objects.filter(pk=other_run.pk).exists())
            self.assertTrue(PlaytestErasure.objects.filter(round=self.round, tester_hash=expected_hash).exists())

    def test_scheduled_purge_reapplies_erasure_ledger_and_expires_old_entries(self):
        tester_uuid = uuid.UUID(self.body["tester_id"])
        operator_purge(reason="player_request", tester_id=tester_uuid, operator=self.operator, apply=True)
        entry = PlaytestErasure.objects.get()

        # Simulate restoring telemetry before re-importing the separately retained ledger.
        entry.delete()
        reinserted = receive_batch(
            {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
        ).receipt.run
        entry.pk = None
        entry.save()
        self.assertGreater(reinserted.expires_at, timezone.now())

        # Scheduled purge deletes the unexpired erased run without touching unrelated runs.
        other_run = self.another_run(tester_id=str(uuid.uuid4()))
        step = purge(apply=True, now=timezone.now())
        self.assertTrue(step["complete"])
        self.assertEqual((step["erasure_runs_deleted"], step["erasure_runs_remaining"]), (1, 0))
        self.assertFalse(PlaytestRun.objects.filter(pk=reinserted.pk).exists())
        self.assertTrue(PlaytestRun.objects.filter(pk=other_run.pk).exists())
        self.assertTrue(PlaytestErasure.objects.filter(pk=entry.pk).exists())

        # Once the ledger entry expires, scheduled purge removes it too.
        expired_step = purge(apply=True, now=entry.expires_at + timedelta(seconds=1))
        self.assertEqual(expired_step["deleted_erasures"], 1)
        self.assertFalse(PlaytestErasure.objects.exists())

    def test_erasure_ledger_cli_rejects_invalid_payloads(self):
        with TemporaryDirectory() as folder:
            bad = Path(folder) / "bad.json"
            bad.write_text('{"format": "wrong", "version": 1, "entries": []}', encoding="utf-8")
            with self.assertRaises(CommandError):
                call_command("playtest_erasures", "apply", "--input", str(bad))
            bad.write_text("{not-json", encoding="utf-8")
            with self.assertRaises(CommandError):
                call_command("playtest_erasures", "apply", "--input", str(bad))
        self.assertEqual(export_erasures()["entries"], [])
        self.assertEqual(apply_erasures(apply=False)["selected_runs"], 0)


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class OperatorPurgeAtomicityTests(TransactionTestCase):
    """Verify per-group atomicity between deletion, budget release, erasure ledger, and audit update."""

    def setUp(self):
        healthy_purge()
        user_model = get_user_model()
        self.operator = user_model.objects.create_user(username="op-atomic", password="x", is_staff=True)
        self.operator.user_permissions.add(Permission.objects.get(codename="manage_playtests"))
        studio = Studio.objects.create(name="Atomic Studio", slug="atomic-studio")
        project = Project.objects.create(studio=studio, title="Atomic Game", slug="atomic-game")
        self.lab = PlaytestProject.objects.create(project=project, is_enabled=True)
        self.build = create_build(project=self.lab, label="Build 1", source_revision="rev-1")
        now = timezone.now()
        self.round = PlaytestRound.objects.create(
            build=self.build,
            label="Round 1",
            question="Atomic?",
            opened_at=now - timedelta(days=1),
            closes_at=now + timedelta(days=5),
            collection_paused=False,
        )
        self.body = json.loads((FIXTURES / "new-run.json").read_text())
        self.body.update(
            collection_id=str(self.round.collection_id),
            round_id=str(self.round.pk),
            build_id=str(self.build.pk),
        )

    def ingest_run(self, *, with_comment=False):
        body = {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
        if with_comment:
            body["comment"] = {"comment_id": str(uuid.uuid4()), "text": "Synthetic note."}
        else:
            body.pop("comment", None)
        return receive_batch(body).receipt.run

    def test_audit_write_failure_rolls_back_run_deletion_budget_and_erasure_ledger(self):
        run = self.ingest_run(with_comment=True)
        budget_before = PlaytestBudget.objects.get(project=self.lab)
        retained_before = (budget_before.retained_events, budget_before.retained_bytes)
        real_update = QuerySet.update

        def fail_audit_update(qs, **kwargs):
            if qs.model is PlaytestOperatorPurge and "deleted_runs" in kwargs:
                raise DatabaseError("injected audit failure")
            return real_update(qs, **kwargs)

        with patch.object(QuerySet, "update", fail_audit_update), self.assertRaises(PurgeRefused) as refused:
            operator_purge(
                reason="player_request",
                tester_id=uuid.UUID(self.body["tester_id"]),
                operator=self.operator,
                apply=True,
            )
        self.assertEqual(refused.exception.code, "purge_batch_failed")
        self.assertEqual(refused.exception.result["deleted_runs"], 0)
        # Deletion, budget release, erasure ledger write, and audit increment all rolled back together.
        self.assertTrue(PlaytestRun.objects.filter(pk=run.pk).exists())
        self.assertFalse(PlaytestErasure.objects.exists())
        budget_after = PlaytestBudget.objects.get(project=self.lab)
        self.assertEqual((budget_after.retained_events, budget_after.retained_bytes), retained_before)
        audit = PlaytestOperatorPurge.objects.get()
        self.assertEqual(
            (audit.deleted_runs, audit.deleted_events, audit.deleted_comments, audit.released_bytes), (0, 0, 0, 0)
        )
        self.assertIsNone(audit.completed_at)

    def test_later_group_failure_keeps_earlier_committed_group_and_exact_audit_totals(self):
        first = self.ingest_run(with_comment=True)
        budget_after_first = PlaytestBudget.objects.get(project=self.lab)
        first_retained = (budget_after_first.retained_events, budget_after_first.retained_bytes)
        second = self.ingest_run(with_comment=False)
        budget_after_both = PlaytestBudget.objects.get(project=self.lab)
        second_only = (
            budget_after_both.retained_events - first_retained[0],
            budget_after_both.retained_bytes - first_retained[1],
        )
        self.round.revoke()
        real_update = QuerySet.update
        audit_updates = 0

        def fail_second_audit_update(qs, **kwargs):
            nonlocal audit_updates
            if qs.model is PlaytestOperatorPurge and "deleted_runs" in kwargs:
                audit_updates += 1
                if audit_updates == 2:
                    raise DatabaseError("injected second group failure")
            return real_update(qs, **kwargs)

        with patch.object(QuerySet, "update", fail_second_audit_update), self.assertRaises(PurgeRefused) as refused:
            operator_purge(
                reason="fabricated_data",
                round_id=self.round.pk,
                operator=self.operator,
                apply=True,
                batch_size=1,
            )
        self.assertEqual(refused.exception.code, "purge_batch_failed")
        # Group 1 committed and stays deleted; group 2 rolled back completely.
        self.assertFalse(PlaytestRun.objects.filter(pk=first.pk).exists())
        self.assertTrue(PlaytestRun.objects.filter(pk=second.pk).exists())
        budget_now = PlaytestBudget.objects.get(project=self.lab)
        self.assertEqual((budget_now.retained_events, budget_now.retained_bytes), second_only)
        audit = PlaytestOperatorPurge.objects.get()
        self.assertEqual(
            (audit.deleted_runs, audit.deleted_events, audit.deleted_comments, audit.released_bytes),
            (1, first_retained[0], 1, first_retained[1]),
        )
        self.assertEqual(refused.exception.result["deleted_runs"], 1)
        self.assertEqual(refused.exception.result["released_bytes"], first_retained[1])
        self.assertIsNone(audit.completed_at)
