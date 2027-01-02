from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from threading import Barrier, Event
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.db import OperationalError, close_old_connections, connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from . import test_ingestion as ingestion_tests
from .ingestion import receive_batch
from .models import PlaytestBudget, PlaytestProject, PlaytestRound, PlaytestRun, PlaytestTrafficHour
from .operations import observe
from .retention import purge, reconcile


@skipUnless(connection.vendor == "postgresql", "PostgreSQL row-lock verification")
@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class RetentionConcurrencyTests(TransactionTestCase):
    setUp = ingestion_tests.ReceiverConcurrencyTests.setUp

    def old_run(self):
        past = timezone.now() - timedelta(days=220)
        round_ = PlaytestRound.objects.create(
            build=self.build,
            label="Expired fixture",
            question="Fixture",
            is_test=True,
            collection_paused=False,
            opened_at=past - timedelta(days=1),
            closes_at=past + timedelta(days=5),
        )
        body = deepcopy(self.body)
        body.update(
            collection_id=str(round_.collection_id),
            round_id=str(round_.pk),
            run_id=str(uuid.uuid4()),
            batch_id=str(uuid.uuid4()),
        )
        with patch("apps.playtests.ingestion.timezone.now", return_value=past):
            receipt = receive_batch(body).receipt
        # Expired but still inside the maintenance grace window during the race.
        PlaytestRun.objects.update(expires_at=timezone.now() - timedelta(hours=1))
        return receipt.run

    def race(self, functions):
        barrier = Barrier(len(functions))

        def execute(function):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return function()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(functions)) as pool:
            futures = [pool.submit(execute, function) for function in functions]
            return [future.result(timeout=30) for future in futures]

    def test_ingestion_and_purge_share_project_lock_and_keep_correct_budget(self):
        expired = self.old_run()
        results = self.race([lambda: purge(apply=True), lambda: receive_batch(self.body)])
        self.assertEqual(results[0]["deleted_runs"], 1)
        self.assertFalse(PlaytestRun.objects.filter(pk=expired.pk).exists())
        self.assertEqual(PlaytestRun.objects.count(), 1)
        budget = PlaytestBudget.objects.get(project=self.lab)
        self.assertEqual(budget.retained_events, 5)
        live = PlaytestRun.objects.get()
        self.assertEqual(
            budget.retained_bytes,
            sum(live.events.values_list("size_bytes", flat=True))
            + sum(live.receipts.values_list("metadata_bytes", flat=True)),
        )

    def test_simultaneous_purges_never_double_release_budget(self):
        self.old_run()
        result = self.race([lambda: purge(apply=True), lambda: purge(apply=True)])
        self.assertEqual(sum(item["deleted_runs"] for item in result), 1)
        self.assertEqual(PlaytestBudget.objects.get().retained_bytes, 0)
        self.assertFalse(PlaytestRun.objects.exists())

    def test_aggregate_observations_do_not_lose_concurrent_updates(self):
        def many():
            for _ in range(25):
                observe(
                    method="POST",
                    status=201,
                    received_bytes=100,
                    accepted_events=2,
                    accepted_payload_bytes=50,
                    duration_ms=80,
                )

        self.race([many, many])
        row = PlaytestTrafficHour.objects.get()
        self.assertEqual((row.requests, row.accepted_events, row.lt100), (50, 100, 50))

    def test_reconcile_sets_lock_and_statement_timeouts_before_row_lock(self):
        with CaptureQueriesContext(connection) as captured:
            reconcile(self.lab.pk, apply=True)
        sqls = [query["sql"] for query in captured]
        lock_timeout_idx = next(i for i, sql in enumerate(sqls) if "SET LOCAL lock_timeout" in sql)
        statement_timeout_idx = next(i for i, sql in enumerate(sqls) if "SET LOCAL statement_timeout" in sql)
        for_update_idx = next(i for i, sql in enumerate(sqls) if "FOR UPDATE" in sql)
        self.assertLess(lock_timeout_idx, for_update_idx)
        self.assertLess(statement_timeout_idx, for_update_idx)

    def test_reconcile_fails_fast_when_project_row_lock_is_held(self):
        locked = Event()
        release = Event()

        def hold_lock():
            close_old_connections()
            try:
                with transaction.atomic():
                    PlaytestProject.objects.select_for_update().get(pk=self.lab.pk)
                    locked.set()
                    release.wait(timeout=10)
            finally:
                connections.close_all()

        def try_reconcile():
            close_old_connections()
            try:
                self.assertTrue(locked.wait(timeout=10))
                with self.assertRaises(OperationalError):
                    reconcile(self.lab.pk, apply=True)
            finally:
                release.set()
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            holder = pool.submit(hold_lock)
            caller = pool.submit(try_reconcile)
            caller.result(timeout=15)
            holder.result(timeout=15)

    def test_tester_erasure_removes_new_run_committed_while_deletion_waits(self):
        from django.contrib.auth import get_user_model
        from django.test import Client

        from . import ingestion, retention
        from .contract import compact
        from .models import PlaytestErasure, PlaytestTester

        operator = get_user_model().objects.create_superuser(username="erasure-race", password="x")
        receive_batch(self.body)
        body = {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
        folding, deleting = Event(), Event()
        original_fold, original_purge = ingestion.fold_events, retention._purge_group

        def hold_fold(*args, **kwargs):
            folding.set()
            self.assertTrue(deleting.wait(timeout=10))
            return original_fold(*args, **kwargs)

        def announce_delete(*args, **kwargs):
            deleting.set()
            return original_purge(*args, **kwargs)

        def upload():
            return (
                Client().post("/api/playtests/v1/batches/", compact(body), content_type="application/json").status_code
            )

        def erase():
            self.assertTrue(folding.wait(timeout=10))
            return retention.operator_purge(
                reason="player_request", tester_id=body["tester_id"], operator=operator, apply=True, batch_size=1
            )

        with (
            patch.object(ingestion, "fold_events", side_effect=hold_fold),
            patch.object(retention, "_purge_group", side_effect=announce_delete),
        ):
            result = self.race([upload, erase])
        self.assertEqual((result[0], result[1]["deleted_runs"]), (201, 2))
        self.assertFalse(PlaytestRun.objects.exists())
        self.assertFalse(PlaytestTester.objects.exists())
        self.assertTrue(PlaytestErasure.objects.exists())
        self.assertEqual(PlaytestBudget.objects.get(project=self.lab).retained_bytes, 0)

    def test_tester_erasure_between_admission_and_transaction_is_terminal_over_http(self):
        from django.contrib.auth import get_user_model
        from django.test import Client

        from . import receiver, retention
        from .contract import compact
        from .models import PlaytestTester

        operator = get_user_model().objects.create_superuser(username="erasure-admission", password="x")
        receive_batch(self.body)
        body = {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
        admitted, erased = Event(), Event()
        original_rate = receiver.consume_rate

        def hold_rate(*args, **kwargs):
            if args[0].startswith("project:"):
                admitted.set()
                self.assertTrue(erased.wait(timeout=10))
            return original_rate(*args, **kwargs)

        def upload():
            response = Client().post("/api/playtests/v1/batches/", compact(body), content_type="application/json")
            return response.status_code, response.json()

        def erase():
            self.assertTrue(admitted.wait(timeout=10))
            try:
                return retention.operator_purge(
                    reason="player_request", tester_id=body["tester_id"], operator=operator, apply=True
                )
            finally:
                erased.set()

        with patch.object(receiver, "consume_rate", side_effect=hold_rate):
            result = self.race([upload, erase])
        self.assertEqual(result[0], (410, {"error": "tester_erased"}))
        self.assertFalse(PlaytestRun.objects.exists())
        self.assertFalse(PlaytestTester.objects.exists())
        self.assertEqual(PlaytestBudget.objects.get(project=self.lab).retained_bytes, 0)

    def test_imported_erasure_waits_for_in_flight_http_upload_before_discovery(self):
        from django.test import Client

        from . import ingestion, retention
        from .contract import compact
        from .models import PlaytestTester

        folding, importing = Event(), Event()
        original_fold, original_upsert = ingestion.fold_events, retention._upsert_erasure
        now = timezone.now()
        payload = {
            "format": retention.ERASURE_EXPORT_FORMAT,
            "version": retention.ERASURE_EXPORT_VERSION,
            "entries": [
                {
                    "round_id": self.body["round_id"],
                    "tester_hash": retention.tester_erasure_hash(self.body["round_id"], self.body["tester_id"]),
                    "reason": "player_request",
                    "created_at": now.isoformat(),
                    "expires_at": retention.retention_expiry(now).isoformat(),
                }
            ],
        }

        def hold_fold(*args, **kwargs):
            folding.set()
            self.assertTrue(importing.wait(timeout=10))
            return original_fold(*args, **kwargs)

        def announce_import(*args, **kwargs):
            importing.set()
            return original_upsert(*args, **kwargs)

        def upload():
            return (
                Client()
                .post("/api/playtests/v1/batches/", compact(self.body), content_type="application/json")
                .status_code
            )

        def erase():
            self.assertTrue(folding.wait(timeout=10))
            with CaptureQueriesContext(connections["default"]) as queries:
                result = retention.apply_erasures(payload=payload)
            sql = [query["sql"] for query in queries]
            lock = next(i for i, query in enumerate(sql) if "FOR UPDATE" in query)
            ledger_write = next(
                i for i, query in enumerate(sql) if query.startswith('INSERT INTO "playtests_playtesterasure"')
            )
            self.assertLess(lock, ledger_write)
            return result

        with (
            patch.object(ingestion, "fold_events", side_effect=hold_fold),
            patch.object(retention, "_upsert_erasure", side_effect=announce_import),
        ):
            result = self.race([upload, erase])
        self.assertEqual((result[0], result[1]["deleted_runs"], result[1]["remaining_runs"]), (201, 1, 0))
        self.assertFalse(PlaytestRun.objects.exists())
        self.assertFalse(PlaytestTester.objects.exists())
