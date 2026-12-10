"""Contract and receiver checks using exact synthetic Unity sealed bodies."""

from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .adapters import get_adapter
from .adapters.awakening3 import RunSummary, summarize_cohort, validate_stream
from .contract import compact, validate_bytes
from .errors import ContractViolation
from .models import PlaytestBuild, PlaytestEvent, PlaytestRun
from .tests import LabFixture

FIXTURES = Path(__file__).resolve().parents[2] / "contracts/playtests/awakening-3/fixtures"
MANIFEST = json.loads((FIXTURES / "manifest.json").read_text())


def load(name):
    return json.loads((FIXTURES / name).read_text())


def summary(names):
    batches = [load(name) for name in names]
    # Comment batches can repeat a terminal event; streams below omit those duplicates.
    events = sorted(((b["session_id"], e) for b in batches for e in b["events"]), key=lambda item: item[1]["sequence"])
    validate_stream(events, batches[0]["coverage"])
    report = RunSummary(batches[0]["coverage"])
    for session, event in events:
        report.add(session, event)
    return report.result()


class Awakening3ContractTests(SimpleTestCase):
    def test_valid_and_invalid_fixtures(self):
        for name in MANIFEST["valid_batches"]:
            with self.subTest(name=name):
                validate_bytes((FIXTURES / name).read_bytes())
        for name in MANIFEST["invalid_batches"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_bytes((FIXTURES / name).read_bytes())

    def test_decisions_and_annual_state_do_not_double_count_spending_or_clock(self):
        report = summary(MANIFEST["synthetic_stream"])
        occult = next(row for row in report["threats"] if row["kind"] == "occult")
        self.assertEqual(
            occult,
            {
                "kind": "occult",
                "label": "Amenaza oculta",
                "spawned": 4,
                "resolved": 4,
                "counter": 1,
                "scatter": 1,
                "silence": 1,
                "ignored": 1,
            },
        )
        self.assertEqual(report["snapshots"][0]["game_month"], 12)
        self.assertEqual(report["snapshots"][0]["awareness"], 25)
        self.assertEqual(report["awareness_points"], "12,75.0000")
        self.assertEqual(report["threat_decisions"][-1]["losses"]["followers"], 24)
        self.assertEqual(report["speed_changes"][0]["new"], 2)
        self.assertEqual(report["reason_label"], "Victoria")
        baseline = get_adapter("awakening-2").RunSummary("from_start")
        for name in MANIFEST["synthetic_stream"]:
            b = load(name)
            for e in b["events"]:
                baseline.add(b["session_id"], e)
        old = baseline.result()
        self.assertNotIn("telemetry_v3", old)
        self.assertEqual(report["spent"], old["spent"])
        self.assertEqual(report["clock"], old["clock"])

    def test_partial_capture_does_not_invent_spawn_or_zero_awareness(self):
        b = load("unity/batch-02.json")
        event = next(e for e in b["events"] if e["type"] == "threat_resolved")
        report = RunSummary("partial")
        report.add(b["session_id"], event)
        result = report.result()
        self.assertEqual(sum(t["spawned"] for t in result["threats"]), 0)
        self.assertEqual(sum(t["resolved"] for t in result["threats"]), 1)
        self.assertEqual(result["awareness_curve"], [])
        self.assertFalse(result["complete"])

    def test_cohort_counts_and_medians_keep_the_number_of_observed_runs(self):
        report = summary(MANIFEST["synthetic_stream"])
        other = deepcopy(report)
        other["snapshots"][0]["awareness"] = 45
        report["tester_id"] = "a"
        other["tester_id"] = "b"
        result = summarize_cohort([report, other])
        self.assertEqual(result["awareness_curve"], [{"game_month": 12, "awareness": 35, "samples": 2}])
        self.assertEqual(result["speed_changes"], [{"previous": 0, "new": 2, "count": 2}])
        self.assertEqual(sum(t["ignored"] for t in result["threats"]), 2)
        html = render_to_string("playtests/adapters/awakening/_awakening3.html", {"telemetry": result, "cohort": True})
        self.assertIn('points="12,65.0000"', html)
        self.assertIn("Ignoradas", html)
        self.assertIn("Mediana", html)

    def test_duplicate_annual_month_is_rejected_across_batches(self):
        batches = [load(name) for name in MANIFEST["synthetic_stream"]]
        items = [(b["session_id"], e) for b in batches for e in b["events"]]
        session, snapshot = next((sid, e) for sid, e in items if e["type"] == "month_snapshot")
        duplicate = deepcopy(snapshot)
        duplicate["sequence"] += 1
        # A separate direct validator check isolates the new month singleton invariant.
        with self.assertRaises(ContractViolation):
            validate_stream([(session, snapshot), (session, duplicate)], "partial")

    def test_each_finish_reason_and_v3_ruleset_remain_explicit(self):
        for reason, outcome, month, label in (
            ("awakened", "won", 213, "Victoria"),
            ("world_awareness", "lost", 213, "Awareness"),
            ("deadline", "lost", 224, "Plazo"),
            ("conceded", "lost", 213, "Cierre voluntario"),
        ):
            with self.subTest(reason=reason):
                b = load("conceded.json")
                b["events"][-1].update(game_month=month, data={"reason": reason, "outcome": outcome})
                validate_bytes(compact(b))
                report = RunSummary("from_start")
                for e in b["events"]:
                    report.add(b["session_id"], e)
                self.assertEqual(report.result()["reason_label"], label)
        for ruleset in ("alignment-3", "alignment-4"):
            build = PlaytestBuild(label="Test", source_revision="test", adapter="awakening-3", ruleset=ruleset)
            # Only field/adapter validation; no database is accessed in SimpleTestCase.
            build.clean_fields(exclude=["project"])
            build.clean()
        with self.assertRaises(ValidationError):
            PlaytestBuild(adapter="awakening-2", ruleset="alignment-4").clean()


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class Awakening3ReceiverTests(LabFixture):
    def setUp(self):
        PlaytestBuild.objects.filter(pk=self.build.pk).update(adapter="awakening-3", ruleset="alignment-3")
        self.build.refresh_from_db()
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.collection_paused = False
        self.round.save()
        self.round.open()

    def send(self, name):
        b = load(name)
        b.update(collection_id=str(self.round.collection_id), build_id=str(self.build.pk), round_id=str(self.round.pk))
        return self.client.post("/api/playtests/v1/batches/", compact(b), content_type="application/json")

    def test_unity_batches_reconcile_summaries_idempotency_and_private_views(self):
        for name in MANIFEST["synthetic_stream"] + ["unity/batch-04.json"]:
            response = self.send(name)
            self.assertEqual(response.status_code, 201, response.content)
        run = PlaytestRun.objects.get()
        self.assertEqual(run.summary_version, "awakening-3:1")
        self.assertEqual(run.summary["threats"][2]["ignored"], 1)
        count = PlaytestEvent.objects.count()
        self.assertEqual(self.send("unity/batch-02.json").status_code, 200)
        self.assertEqual(PlaytestEvent.objects.count(), count)
        self.client.force_login(self.reader)
        response = self.client.get(reverse("playtests:run", args=[self.lab.pk, self.round.pk, run.pk]))
        self.assertContains(response, "Awareness en las fotos anuales")
        self.assertContains(response, "Amenaza resuelta")
        self.assertContains(response, "legal_responses")
        response = self.client.get(reverse("playtests:review_round", args=[self.lab.pk, self.round.pk]))
        self.assertContains(response, "Causas de cierre")
        self.assertContains(response, 'points="12,75.0000"')

    def test_actual_engine_stream_accepts_terminal_comment_before_earlier_batches(self):
        now = timezone.now()
        for index, name in enumerate(MANIFEST["engine_stream"]):
            # Model normal client pacing so the seventh body respects the six-request burst.
            with patch("apps.playtests.rates.timezone.now", return_value=now + timedelta(seconds=index * 6)):
                response = self.send(name)
            self.assertEqual(response.status_code, 201, response.content)
        run = PlaytestRun.objects.get()
        self.assertTrue(run.summary["complete"])
        self.assertEqual(run.summary["missing_sequences"], 0)
        self.assertEqual([r["game_month"] for r in run.summary["snapshots"]], list(range(12, 217, 12)))
        self.assertGreater(sum(r["spawned"] for r in run.summary["threats"]), 0)

    def test_alignment_4_conceded_is_received_and_labelled(self):
        PlaytestBuild.objects.filter(pk=self.build.pk).update(ruleset="alignment-4")
        response = self.send("conceded.json")
        self.assertEqual(response.status_code, 201, response.content)
        run = PlaytestRun.objects.get()
        self.assertEqual(run.summary["reason"], "conceded")
        self.assertEqual(run.summary["reason_label"], "Cierre voluntario")
