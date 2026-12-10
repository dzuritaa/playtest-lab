"""Unavailable summaries stay separate from gameplay observations."""

from datetime import timedelta
import json
import uuid

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .ingestion import receive_batch
from .models import PlaytestRun, PlaytestTester
from .replay import mark_stale
from .review import cohort, filtered_runs
from .summaries import observed_summary
from .test_ingestion import FIXTURES
from .tests import LabFixture


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class SummaryAbsenceTests(LabFixture):
    def setUp(self):
        cache.clear()
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.collection_paused = False
        self.round.save()
        self.round.open()
        body = json.loads((FIXTURES / "loss-run.json").read_text())
        body.update(
            collection_id=str(self.round.collection_id), round_id=str(self.round.pk), build_id=str(self.build.pk)
        )
        self.run = receive_batch(body).receipt.run
        self.run.refresh_from_db()
        self.finished = dict(self.run.summary)
        self.assertIn(self.finished["outcome"], ("won", "lost"))
        self.client.force_login(self.reader)
        self.url = reverse("playtests:review_round", args=[self.lab.pk, self.round.pk])

    def test_pending_finished_run_has_no_invented_metrics_in_html_or_exports(self):
        mark_stale(self.run)
        self.run.refresh_from_db()
        self.assertEqual(observed_summary(self.run), {"summary_unavailable": True, "coverage": self.run.coverage})
        response = self.client.get(self.url)
        summary = response.context["summary"]
        self.assertEqual((summary["runs"], summary["observed_runs"], summary["summary_unavailable"]), (1, 0, 1))
        self.assertEqual((summary["finished"], summary["unfinished"]), (0, 0))
        self.assertContains(response, "Unavailable", count=4)
        self.assertNotContains(response, "0:00")
        exported = self.client.get(reverse("playtests:round_export", args=[self.lab.pk, self.round.pk]))
        data = json.loads(b"".join(exported.streaming_content))
        self.assertTrue(data["runs"][0]["summary_unavailable"])
        self.assertNotIn("observed_ms", data["runs"][0])
        self.assertNotIn("outcome", data["runs"][0])
        run_page = self.client.get(reverse("playtests:run", args=[self.lab.pk, self.round.pk, self.run.pk]))
        self.assertContains(run_page, "Unavailable")
        exported = self.client.get(reverse("playtests:run_export", args=[self.lab.pk, self.round.pk, self.run.pk]))
        self.assertTrue(json.loads(b"".join(exported.streaming_content))["summary"]["summary_unavailable"])

    def test_mixed_cohort_aggregates_only_current_summaries_and_filters_explain_exclusions(self):
        tester = PlaytestTester.objects.create(round=self.round, client_id=uuid.uuid4())
        pending = PlaytestRun.objects.create(
            project=self.lab,
            round=self.round,
            tester=tester,
            client_id=uuid.uuid4(),
            coverage="from_start",
            expires_at=self.run.expires_at,
            summary=self.finished,
            summary_version="stale-version",
        )
        for state in ("stale", "pending", "failed"):
            if state == "pending":
                mark_stale(pending)
            elif state == "failed":
                PlaytestRun.objects.filter(pk=pending.pk).update(
                    summary=self.finished, summary_version=self.run.summary_version, rebuild_failed_at=timezone.now()
                )
            with self.subTest(state=state):
                summary = cohort(
                    PlaytestRun.objects.filter(round=self.round).select_related("tester", "round__build"),
                    self.build.adapter,
                )
                self.assertEqual(
                    (summary["runs"], summary["testers"], summary["observed_runs"], summary["summary_unavailable"]),
                    (2, 2, 1, 1),
                )
                self.assertEqual((summary["finished"], summary["unfinished"]), (1, 0))
                self.assertEqual(sum(row["count"] for row in summary["choices"]["difficulty"]), 1)
                self.assertEqual(summary["clock"], self.finished["clock"])
                filtered = filtered_runs(self.reader, self.lab, self.round, {"difficulty": "normal"})
                self.assertEqual(list(filtered.values_list("pk", flat=True)), [self.run.pk])
                self.assertFalse(filtered_runs(self.reader, self.lab, self.round, {"difficulty": "unknown"}).exists())
                response = self.client.get(self.url, {"difficulty": "normal"})
                self.assertEqual(response.context["summary_filter_exclusions"], 1)
                self.assertContains(response, "1 runs in scope were excluded")
                exported = self.client.get(
                    reverse("playtests:round_export", args=[self.lab.pk, self.round.pk]), {"difficulty": "normal"}
                )
                data = json.loads(b"".join(exported.streaming_content))
                self.assertEqual(data["summary"]["summary_filter_exclusions"], 1)
