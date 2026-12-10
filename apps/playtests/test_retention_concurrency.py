from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.db import close_old_connections, connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from . import test_ingestion as ingestion_tests
from .ingestion import receive_batch
from .models import PlaytestBudget, PlaytestRound, PlaytestRun, PlaytestTrafficHour
from .operations import observe
from .retention import purge


@skipUnless(connection.vendor == "postgresql", "PostgreSQL row-lock verification")
@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class RetentionConcurrencyTests(TransactionTestCase):
    setUp = ingestion_tests.ReceiverConcurrencyTests.setUp

    def old_run(self):
        past = timezone.now() - timedelta(days=220)
        round_ = PlaytestRound.objects.create(build=self.build, label="Expired fixture", question="Fixture", collection_paused=False,
                    opened_at=past - timedelta(days=1), closes_at=past + timedelta(days=5))
        body = deepcopy(self.body)
        body.update(collection_id=str(round_.collection_id), round_id=str(round_.pk), run_id=str(uuid.uuid4()), batch_id=str(uuid.uuid4()))
        with patch("apps.playtests.ingestion.timezone.now", return_value=past):
            receipt, _ = receive_batch(body)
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
        self.assertEqual(budget.retained_bytes, sum(live.events.values_list("size_bytes", flat=True)) + sum(live.receipts.values_list("metadata_bytes", flat=True)))

    def test_simultaneous_purges_never_double_release_budget(self):
        self.old_run()
        result = self.race([lambda: purge(apply=True), lambda: purge(apply=True)])
        self.assertEqual(sum(item["deleted_runs"] for item in result), 1)
        self.assertEqual(PlaytestBudget.objects.get().retained_bytes, 0)
        self.assertFalse(PlaytestRun.objects.exists())

    def test_aggregate_observations_do_not_lose_concurrent_updates(self):
        def many():
            for _ in range(25):
                observe(method="POST", status=201, received_bytes=100, accepted_events=2, accepted_payload_bytes=50, duration_ms=80)
        self.race([many, many])
        row = PlaytestTrafficHour.objects.get()
        self.assertEqual((row.requests, row.accepted_events, row.lt100), (50, 100, 50))
