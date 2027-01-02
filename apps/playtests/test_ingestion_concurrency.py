"""PostgreSQL lock behaviour of incremental ingestion: per-run serialization only."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
import json
from threading import Barrier, Event
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.db import close_old_connections, connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from . import test_ingestion as ingestion_tests
from .contract import LIMITS
from .ingestion import receive_batch
from .models import PlaytestBudget, PlaytestEvent, PlaytestReceipt, PlaytestRound, PlaytestRun
from .replay import replay, stored_items
from .retention import charges, purge


def tester_body(body, *, tester=None):
    body = deepcopy(body)
    body.update(
        tester_id=tester or str(uuid.uuid4()),
        run_id=str(uuid.uuid4()),
        session_id=str(uuid.uuid4()),
        batch_id=str(uuid.uuid4()),
    )
    for event in body["events"]:
        event["event_id"] = str(uuid.uuid4())
    return body


def split(body, sizes):
    """Consecutive batches of one run, in sequence order."""
    parts, start = [], 0
    for size in sizes:
        part = deepcopy(body)
        part.update(batch_id=str(uuid.uuid4()), events=body["events"][start : start + size])
        parts.append(part)
        start += size
    return parts


@skipUnless(connection.vendor == "postgresql", "PostgreSQL row-lock verification")
@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class IngestionLockTests(TransactionTestCase):
    setUp = ingestion_tests.ReceiverConcurrencyTests.setUp

    def paused_ingestion(self, body, inside, release):
        """Ingest ``body`` but stop inside the transaction, after all row locks are taken."""

        def hold(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if sql.startswith('INSERT INTO "playtests_playtestevent"'):
                inside.set()
                release.wait(timeout=15)
            return result

        close_old_connections()
        try:
            with connection.execute_wrapper(hold):
                return receive_batch(body).created
        finally:
            connections.close_all()

    def isolated(self, function):
        close_old_connections()
        try:
            return function()
        finally:
            connections.close_all()

    def test_second_tester_of_the_project_is_not_serialized_behind_the_first(self):
        first, second = tester_body(self.body), tester_body(self.body)
        inside, release, done = Event(), Event(), Event()

        def other():
            created = receive_batch(second).created
            done.set()
            return created

        with ThreadPoolExecutor(max_workers=2) as pool:
            held = pool.submit(self.paused_ingestion, first, inside, release)
            try:
                self.assertTrue(inside.wait(timeout=10))
                parallel = pool.submit(self.isolated, other)
                # Under a project-wide lock this would wait until the first batch commits.
                self.assertTrue(done.wait(timeout=10))
            finally:
                release.set()
            self.assertTrue(parallel.result(timeout=15))
            self.assertTrue(held.result(timeout=15))
        self.assertEqual(PlaytestRun.objects.count(), 2)
        self.assertEqual(PlaytestBudget.objects.get().daily_events, 10)

    def test_maintenance_project_lock_waits_for_in_flight_batches(self):
        past = timezone.now() - timedelta(days=220)
        expired_round = PlaytestRound.objects.create(
            build=self.build,
            label="Expired",
            question="Fixture",
            is_test=True,
            collection_paused=False,
            opened_at=past - timedelta(days=1),
            closes_at=past + timedelta(days=5),
        )
        old = tester_body(self.body)
        old.update(collection_id=str(expired_round.collection_id), round_id=str(expired_round.pk))
        with patch("apps.playtests.ingestion.timezone.now", return_value=past):
            receive_batch(old)
        PlaytestRun.objects.update(expires_at=timezone.now() - timedelta(hours=1))
        inside, release = Event(), Event()
        with ThreadPoolExecutor(max_workers=2) as pool:
            held = pool.submit(self.paused_ingestion, tester_body(self.body), inside, release)
            try:
                self.assertTrue(inside.wait(timeout=10))
                # purge takes the project row FOR UPDATE with a 1 s lock timeout: it fails fast.
                blocked = pool.submit(self.isolated, lambda: purge(apply=True)).result(timeout=15)
            finally:
                release.set()
            held.result(timeout=15)
        self.assertEqual((blocked["deleted_runs"], blocked["failure_codes"]), (0, ["purge_batch_failed"]))
        self.assertEqual(purge(apply=True)["deleted_runs"], 1)
        budget = PlaytestBudget.objects.get()
        self.assertEqual(
            (budget.retained_events, budget.retained_bytes),
            (5, charges(PlaytestRun.objects.all())["bytes"]),
        )

    def test_parallel_testers_finish_without_deadlocks_and_with_exact_accounting(self):
        shared_tester = str(uuid.uuid4())
        runs = [tester_body(self.body) for _ in range(4)]
        runs += [tester_body(self.body, tester=shared_tester) for _ in range(2)]
        streams = [split(body, (2, 1, 2)) for body in runs]
        barrier = Barrier(len(streams))

        def send(batches):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return [receive_batch(batch).created for batch in batches]
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(streams)) as pool:
            results = [future.result(timeout=60) for future in [pool.submit(send, s) for s in streams]]
        self.assertEqual(results, [[True, True, True]] * len(streams))
        self.assertEqual(PlaytestEvent.objects.count(), 5 * len(streams))
        self.assertEqual(PlaytestReceipt.objects.count(), 3 * len(streams))
        budget = PlaytestBudget.objects.get()
        expected = charges(PlaytestRun.objects.all())
        self.assertEqual((budget.daily_events, budget.retained_events), (expected["events"], expected["events"]))
        self.assertEqual(budget.retained_bytes, expected["bytes"])
        for run in PlaytestRun.objects.select_related("round__build"):
            has_gaps, summary, _ = replay(
                run.round.build.adapter, stored_items(run, LIMITS["max_sequence"]), run.coverage
            )
            self.assertEqual((run.summary, run.has_gaps), (json.loads(json.dumps(summary)), has_gaps))
