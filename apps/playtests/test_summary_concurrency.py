from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier
from unittest import skipUnless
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
        self.assertEqual(run.summary["last_sequence"], event["sequence"])
