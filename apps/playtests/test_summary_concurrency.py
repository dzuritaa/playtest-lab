from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.db import close_old_connections, connection, connections
from django.test import TransactionTestCase, override_settings

from .ingestion import receive_batch
from .models import PlaytestRun
from .reporting import summarize_for
from .summaries import rebuild
from .test_ingestion import ReceiverConcurrencyTests


@skipUnless(connection.vendor == "postgresql", "PostgreSQL project-lock verification")
@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class SummaryConcurrencyTests(TransactionTestCase):
    setUp = ReceiverConcurrencyTests.setUp

    def test_rebuild_and_ingestion_cannot_publish_a_stale_summary(self):
        receive_batch(self.body)
        extra = deepcopy(self.body)
        extra["batch_id"] = str(uuid.uuid4())
        event = deepcopy(extra["events"][-1])
        event.update(sequence=event["sequence"] + 1, event_id=str(uuid.uuid4()))
        extra["events"] = [event]
        barrier = Barrier(2)

        def execute(fn):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return fn()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [
                pool.submit(execute, lambda: rebuild(apply=True, force=True)),
                pool.submit(execute, lambda: receive_batch(extra)),
            ]
            for task in tasks:
                task.result(timeout=30)
        run = PlaytestRun.objects.select_related("round__build").get()
        expected = summarize_for(run.round.build.adapter, run.events.values_list("session_id", "payload"), run.coverage)
        self.assertEqual(run.summary, expected)
        self.assertEqual(run.summary["events"], len(self.body["events"]) + 1)

    def test_ingestion_proceeds_while_rebuild_replays_and_rebuild_then_skips_the_changed_run(self):
        from threading import Event

        from . import replay as replay_lib

        receive_batch(self.body)
        PlaytestRun.objects.update(summary={}, summary_version="")
        extra = deepcopy(self.body)
        extra["batch_id"] = str(uuid.uuid4())
        event = deepcopy(extra["events"][-1])
        event.update(sequence=event["sequence"] + 1, event_id=str(uuid.uuid4()))
        extra["events"] = [event]
        replaying, release = Event(), Event()
        original = replay_lib.replay

        def slow_replay(adapter, items, coverage):
            replaying.set()
            release.wait(timeout=30)
            return original(adapter, items, coverage)

        def execute(fn):
            close_old_connections()
            try:
                return fn()
            finally:
                connections.close_all()

        with patch("apps.playtests.replay.replay", side_effect=slow_replay):
            with ThreadPoolExecutor(max_workers=2) as pool:
                rebuilding = pool.submit(execute, lambda: rebuild(apply=True))
                self.assertTrue(replaying.wait(timeout=10))
                # Ingestion takes the project row FOR SHARE: it must not wait for the replay.
                ingested = pool.submit(execute, lambda: receive_batch(extra))
                created = ingested.result(timeout=10).created
                release.set()
                result = rebuilding.result(timeout=30)
        self.assertTrue(created)
        self.assertEqual((result["rebuilt"], result["changed"], result["failed"]), (0, 1, []))
        run = PlaytestRun.objects.select_related("round__build").get()
        self.assertEqual(run.events.count(), len(self.body["events"]) + 1)
