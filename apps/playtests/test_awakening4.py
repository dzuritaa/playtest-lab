"""Synthetic contract checks and actual Core/GameSession exports from alignment-5."""

from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path

from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from adapters_builtin.awakening4 import RunSummary, summarize_cohort, validate_stream

from .adapters import get_adapter
from .contract import compact, validate_bytes
from .errors import ContractViolation
from .models import PlaytestBuild, PlaytestEvent, PlaytestRun
from .tests import LabFixture

FIXTURES = Path(__file__).resolve().parents[2] / "contracts/playtests/awakening-4/fixtures"
MANIFEST = json.loads((FIXTURES / "manifest.json").read_text())


def load(name):
    return json.loads((FIXTURES / name).read_text())


def stream():
    return [
        (batch["session_id"], event)
        for name in MANIFEST["synthetic_stream"]
        for batch in [load(name)]
        for event in batch["events"]
    ]


def summary(items=None, coverage="from_start"):
    report = RunSummary(coverage)
    for session, event in stream() if items is None else items:
        report.add(session, event)
    return report.result()


class Awakening4ContractTests(SimpleTestCase):
    def test_valid_and_invalid_fixtures(self):
        for name in MANIFEST["valid_batches"]:
            with self.subTest(name=name):
                validate_bytes((FIXTURES / name).read_bytes())
        for name in MANIFEST["invalid_batches"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_bytes((FIXTURES / name).read_bytes())
        self.assertFalse(validate_stream(stream(), "from_start"))

    def test_offering_is_an_answer_with_zero_threat_losses_and_its_own_counts(self):
        batch = validate_bytes((FIXTURES / "offering.json").read_bytes())
        items = [(batch["session_id"], e) for e in batch["events"]]
        report = summary(items)
        cohort = summarize_cohort([{**report, "tester_id": "a"}])
        for result in (report, cohort):
            self.assertEqual(sum(row["offering"] for row in result["threats"]), 1)
            self.assertEqual(sum(row["ignored"] for row in result["threats"]), 0)
            self.assertEqual(sum(row["resolved"] for row in result["threats"]), 1)
            html = render_to_string("adapters_builtin/awakening/_awakening3.html", {"telemetry": result})
            self.assertIn("Offerings", html)
        # Older schemas must continue rejecting the new response.
        batch["adapter"] = "awakening-3"
        with self.assertRaises(ValueError):
            validate_bytes(compact(batch))

    def test_cornered_is_defined_by_counter_and_silence_at_spawn(self):
        for mask in range(8):
            batch = load("batch-01.json")
            data = next(e["data"] for e in batch["events"] if e["type"] == "threat_spawned")
            data["legal_responses"] = [
                name for bit, name in enumerate(("counter", "scatter", "silence")) if mask & 1 << bit
            ]
            data["cornered"] = not bool(mask & 5)
            validate_bytes(compact(batch))
            data["cornered"] = not data["cornered"]
            with self.assertRaises(ValueError):
                validate_bytes(compact(batch))

    def test_talent_spending_and_observations_survive_summary_without_double_counts(self):
        report = summary()
        self.assertTrue(report["complete"])
        self.assertNotIn("doctrine", report)
        self.assertEqual(report["spent"], {"influence": 402.5, "dread": 35, "followers": 0})
        self.assertEqual(report["clock"]["elapsed_ms"], 2100)
        self.assertEqual(
            [(r["id"], r["count"]) for r in report["branches"]],
            [("congregation", 1), ("hidden_hand", 2), ("harbinger", 0)],
        )
        self.assertEqual(report["unused_slot_months"], [36])
        self.assertEqual(report["bury_count"], 1)
        self.assertEqual(report["restore_count"], 1)
        self.assertEqual(report["cornered_count"], 1)
        self.assertEqual(report["cornered_threats"][0]["game_month"], 20)
        rite = next(r for r in report["usage"] if r["action"] == "awakening")
        self.assertEqual(rite["count"], 1)
        self.assertEqual(rite["spent"]["influence"], 20)
        self.assertEqual(sum(r["count"] for r in report["usage"] if r["kind"] == "talent_taken"), 3)
        self.assertEqual(sum(t["ignored"] for t in report["threats"]), 1)
        self.assertEqual(len(report["awareness_curve"]), 4)
        self.assertEqual(report["reason"], "awakened")

    def test_partial_capture_keeps_snapshot_totals_separate_from_observed_choices(self):
        batch = load("partial.json")
        items = [(batch["session_id"], e) for e in batch["events"]]
        validate_stream(items, "partial")
        report = summary(items, "partial")
        self.assertEqual(report["talent_choices"], [])
        self.assertEqual(report["snapshots"][0]["talents"], 2)
        self.assertEqual(report["snapshots"][0]["bury_uses"], 1)
        self.assertEqual(report["bury_count"], 0)
        self.assertEqual(report["restore_count"], 0)
        self.assertEqual(report["cornered_count"], 0)
        self.assertEqual(report["unused_slot_months"], [])
        self.assertFalse(report["complete"])

    def test_cohort_uses_observed_talents_and_snapshot_denominators(self):
        full = {**summary(), "tester_id": "a"}
        batch = load("partial.json")
        partial = {**summary([(batch["session_id"], e) for e in batch["events"]], "partial"), "tester_id": "b"}
        report = summarize_cohort([full, partial])
        self.assertNotIn("doctrine", report["choices"])
        self.assertEqual(report["branches"][1], {"id": "hidden_hand", "count": 2, "percent": 67, "runs": 1})
        self.assertEqual(
            report["unused_slot_months"],
            [
                {"game_month": 12, "samples": 1, "with_unused_slots": 0},
                {"game_month": 36, "samples": 1, "with_unused_slots": 1},
                {"game_month": 72, "samples": 2, "with_unused_slots": 0},
                {"game_month": 108, "samples": 1, "with_unused_slots": 0},
            ],
        )
        self.assertEqual((report["bury_count"], report["restore_count"], report["cornered_count"]), (1, 1, 1))
        html = render_to_string("adapters_builtin/awakening/_awakening4.html", {"telemetry": report, "cohort": True})
        self.assertIn("Unused slots in annual snapshots", html)
        self.assertIn("Harbinger", html)
        self.assertEqual(summarize_cohort([])["branches"][0]["count"], 0)

    def test_duplicate_talent_or_slot_is_rejected_across_batches_but_gaps_are_allowed(self):
        choices = [(sid, deepcopy(e)) for sid, e in stream() if e["type"] == "talent_taken"]
        sid, first = choices[0]
        _, second = choices[1]
        second["sequence"] += 1  # Missing sequence is allowed and remains incomplete.
        self.assertTrue(validate_stream([(sid, first), (sid, second)], "partial"))
        for changes in ({"slot": 1}, {"talent": first["data"]["talent"]}):
            duplicate = deepcopy(second)
            duplicate["data"].update(changes)
            with self.assertRaises(ContractViolation):
                validate_stream([(sid, first), (sid, duplicate)], "partial")

    def test_adapter_and_ruleset_pairing_preserves_older_builds(self):
        build = PlaytestBuild(label="Test", source_revision="test", adapter="awakening-4", ruleset="alignment-5")
        build.clean_fields(exclude=["project"])
        build._importing = True  # Explicit historical configuration validation.
        build.clean()
        self.assertEqual(get_adapter("awakening-4").SUMMARY_VERSION, "awakening-4:4")
        for adapter, ruleset in (("awakening-4", "alignment-4"), ("awakening-3", "alignment-5")):
            with self.assertRaises(ValidationError):
                PlaytestBuild(adapter=adapter, ruleset=ruleset).clean()


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class Awakening4ReceiverTests(LabFixture):
    def setUp(self):
        PlaytestBuild.objects.filter(pk=self.build.pk).update(adapter="awakening-4", ruleset="alignment-5")
        self.build.refresh_from_db()
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.collection_paused = False
        self.round.save()
        self.round.open()

    def send(self, name):
        batch = load(name)
        batch.update(
            collection_id=str(self.round.collection_id), build_id=str(self.build.pk), round_id=str(self.round.pk)
        )
        return self.client.post("/api/playtests/v1/batches/", compact(batch), content_type="application/json")

    def test_out_of_order_batches_rebuild_cached_summary_and_private_views(self):
        for name in ("batch-03.json", "batch-01.json", "batch-02.json"):
            response = self.send(name)
            self.assertEqual(response.status_code, 201, response.content)
        run = PlaytestRun.objects.get()
        self.assertEqual(run.summary_version, "awakening-4:4")
        self.assertTrue(run.summary["complete"])
        self.assertEqual(run.summary["cornered_count"], 1)
        count = PlaytestEvent.objects.count()
        self.assertEqual(self.send("batch-02.json").status_code, 200)
        self.assertEqual(PlaytestEvent.objects.count(), count)
        self.client.force_login(self.reader)
        response = self.client.get(reverse("playtests:run", args=[self.lab.pk, self.round.pk, run.pk]))
        self.assertContains(response, "Talents and branch distribution")
        self.assertContains(response, "Talent · hidden_hand")
        self.assertNotContains(response, "Doctrine")
        response = self.client.get(reverse("playtests:review_round", args=[self.lab.pk, self.round.pk]))
        self.assertContains(response, "Cornered at spawn")
        self.assertContains(response, "Ending reasons")
        self.assertNotContains(response, "Doctrine")
        response = self.client.get(reverse("playtests:run_export", args=[self.lab.pk, self.round.pk, run.pk]))
        self.assertContains(response, '"telemetry_v4": true')

    def test_actual_game_exports_ingest_out_of_order_without_mislabeling_offerings(self):
        engine = MANIFEST["engine_streams"][0]
        for name in reversed(engine["batches"]):
            response = self.send(name)
            self.assertEqual(response.status_code, 201, response.content)
        run = PlaytestRun.objects.get()
        self.assertTrue(run.summary["complete"])
        self.assertEqual(
            [choice["talent"] for choice in run.summary["talent_choices"]], ["red_altars", "scapegoats", "offerings"]
        )
        self.assertEqual(sum(row["offering"] for row in run.summary["threats"]), 7)
        self.assertEqual(sum(row["ignored"] for row in run.summary["threats"]), 1)
        self.assertEqual(sum(row["resolved"] for row in run.summary["threats"]), 9)
        self.assertEqual((run.summary["bury_count"], run.summary["restore_count"]), (6, 1))
        self.assertEqual(run.summary["snapshots"][-1]["talents"], 3)

    def test_legacy_event_is_rejected_without_persistence(self):
        response = self.send("doctrine-removed.json")
        self.assertEqual(response.status_code, 422)
        self.assertFalse(PlaytestRun.objects.exists())
