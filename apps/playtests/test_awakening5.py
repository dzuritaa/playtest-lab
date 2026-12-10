"""Alignment-6 contract, durable ingestion and observed Lab summaries."""

from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path

from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from adapters_builtin.awakening5 import RunSummary, summarize_cohort, validate_stream

from .adapters import get_adapter
from .contract import compact, validate_bytes
from .errors import ContractViolation
from .models import PlaytestBuild, PlaytestEvent, PlaytestRun
from .tests import LabFixture

FIXTURES = Path(__file__).resolve().parents[2] / "contracts/playtests/awakening-5/fixtures"
MANIFEST = json.loads((FIXTURES / "manifest.json").read_text())


def load(name):
    return json.loads((FIXTURES / name).read_text())


def stream(names=None):
    return [
        (batch["session_id"], event)
        for name in names or MANIFEST["synthetic_stream"]
        for batch in [load(name)]
        for event in batch["events"]
    ]


def summary(items=None, coverage="from_start"):
    result = RunSummary(coverage)
    for session, event in stream() if items is None else items:
        result.add(session, event)
    return result.result()


class Awakening5ContractTests(SimpleTestCase):
    def test_valid_and_invalid_fixtures_and_streams(self):
        for name in MANIFEST["valid_batches"]:
            with self.subTest(name=name):
                validate_bytes((FIXTURES / name).read_bytes())
        for name in MANIFEST["invalid_batches"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_bytes((FIXTURES / name).read_bytes())
        self.assertFalse(validate_stream(stream(), "from_start"))
        for source in MANIFEST["partial_streams"]:
            self.assertFalse(validate_stream(stream(source["batches"]), source["coverage"]))

    def test_real_game_exports_validate_streams_and_lab_summaries(self):
        for source in MANIFEST["engine_streams"]:
            with self.subTest(source=source["name"]):
                items = stream(source["batches"])
                self.assertFalse(validate_stream(items, source["coverage"]))
                report = {**summary(items), "tester_id": load(source["batches"][0])["tester_id"]}
                self.assertTrue(report["complete"])
                for field in (
                    "outcome",
                    "rite_required",
                    "rite_observed_months",
                    "rite_halted_count",
                    "rite_sacrifices_advanced",
                ):
                    self.assertEqual(report[field], source["expected"][field])
                self.assertEqual(sum(row["forgotten"] for row in report["threats"]), source["expected"]["forgotten"])
                cohort = summarize_cohort([report])
                self.assertEqual(cohort["threats"], report["threats"])
                # Each globally cancelled threat closes an observed threat with zero losses.
                opened = set()
                for _, event in items:
                    data = event["data"]
                    if event["type"] not in ("threat_spawned", "threat_resolved"):
                        continue
                    identity = tuple(data[k] for k in ("region", "kind", "severity", "due_month"))
                    if event["type"] == "threat_spawned":
                        opened.add(identity)
                    elif data["response"] == "forgotten":
                        self.assertIn(identity, opened)
                        opened.remove(identity)
                        self.assertFalse(any(data["losses"].values()))
                    else:
                        opened.discard(identity)

    def test_latest_cumulative_yields_are_not_summed_between_snapshots(self):
        report = summary()
        self.assertTrue(report["complete"])
        self.assertEqual(
            report["talent_yields"],
            [
                {"talent": "congregation", "value": 15.5, "game_month": 216},
                {"talent": "hidden_hand", "value": 0, "game_month": 216},
                {"talent": "world_forgets", "value": 25, "game_month": 216},
            ],
        )
        self.assertEqual(report["spent"], {"influence": 402.5, "dread": 35, "followers": 24})
        self.assertEqual(next(r for r in report["usage"] if r["action"] == "awakening")["count"], 1)
        self.assertEqual((report["bury_count"], report["restore_count"], report["cornered_count"]), (1, 1, 1))
        self.assertNotIn("doctrine", report)

    def test_invocations_and_rite_months_preserve_when_and_why(self):
        report = summary()
        self.assertEqual(report["capstone_invocations"][0]["game_month"], 205)
        self.assertEqual(report["capstone_invocations"][0]["threats_cancelled"], 2)
        self.assertEqual(
            (report["rite_observed_months"], report["rite_halted_count"], report["rite_required"]), (4, 2, 12)
        )
        self.assertEqual([r["game_month"] for r in report["rite_halted_months"]], [206, 207])
        self.assertEqual([r["months"] for r in report["rite_blocker_causes"]], [2, 1, 1, 1, 0])
        self.assertEqual(report["rite_sacrifices_advanced"], 1)
        # Cancelled threats do not become ignored or answered threats by inference.
        self.assertEqual(sum(r["ignored"] for r in report["threats"]), 1)
        self.assertEqual(sum(r["forgotten"] for r in report["threats"]), 2)

    def test_partial_capture_shows_yields_without_inventing_purchases(self):
        report = summary(stream(["partial.json"]), "partial")
        self.assertFalse(report["complete"])
        self.assertEqual(report["talent_choices"], [])
        self.assertEqual(len(report["talent_yields"]), 2)
        self.assertEqual(report["rite_observed_months"], 0)
        self.assertIsNone(report["rite_required"])
        rite = summary(stream(["partial-rite.json"]), "partial")
        self.assertEqual(rite["rite_required"], 8)
        self.assertEqual(rite["capstone_invocations"][0]["talent"], "future_capstone_6")

    def test_cohort_uses_one_latest_sample_per_talent_and_partida(self):
        reports = [{**summary(), "tester_id": "a"}, {**summary(stream(["partial.json"]), "partial"), "tester_id": "b"}]
        result = summarize_cohort(reports)
        self.assertEqual(
            result["capstones"], [{"talent": "world_forgets", "count": 1, "median_month": 205, "months": [205]}]
        )
        self.assertEqual(
            result["talent_yields"][0], {"talent": "congregation", "samples": 2, "total": 20.5, "median": 10.25}
        )
        self.assertEqual((result["rite_halted_count"], result["rite_observed_months"]), (2, 4))
        self.assertEqual(summarize_cohort([])["talent_yields"], [])
        for report, cohort in ((reports[0], False), (result, True)):
            html = render_to_string(
                "adapters_builtin/awakening/_awakening5.html", {"telemetry": report, "cohort": cohort}
            )
            for text in ("Capstones invoked", "Halted rite", "Yield per talent", "world_forgets"):
                self.assertIn(text, html)

    def test_duplicate_invocations_and_months_conflict_even_across_gaps(self):
        for kind in ("capstone_invoked", "rite_month"):
            sid, event = next((sid, deepcopy(e)) for sid, e in stream() if e["type"] == kind)
            duplicate = deepcopy(event)
            duplicate["sequence"] += 2
            with self.subTest(kind=kind), self.assertRaises(ContractViolation):
                validate_stream([(sid, event), (sid, duplicate)], "partial")

    def test_rite_limit_and_fixed_duration_apply_across_batches(self):
        sid, base = next((sid, deepcopy(e)) for sid, e in stream() if e["type"] == "rite_month")
        items = []
        for index in range(25):
            event = deepcopy(base)
            event.update(sequence=index + 10, game_month=index + 1)
            items.append((sid, event))
        self.assertTrue(validate_stream(items[:24], "partial"))
        with self.assertRaises(ContractViolation):
            validate_stream(items, "partial")
        items[1][1]["data"]["required"] = 8
        with self.assertRaises(ContractViolation):
            validate_stream(items[:2], "partial")

    def test_ownership_is_checked_only_when_observable(self):
        items = deepcopy(stream())
        invocation = next(e for _, e in items if e["type"] == "capstone_invoked")
        invocation["data"]["talent"] = "future_capstone_6"
        with self.assertRaises(ContractViolation):
            validate_stream(items, "from_start")
        # Without the missing prefix this observation is valid, not a fabricated purchase.
        self.assertTrue(validate_stream(items[18:], "from_start"))
        items = deepcopy(stream())
        snapshot = next(e for _, e in items if e["type"] == "month_snapshot" and e["data"]["talents"] == 2)
        snapshot["data"]["yields"] = {"hidden_hand": 0, "unknown_talent": 1}
        with self.assertRaises(ContractViolation):
            validate_stream(items, "from_start")

    def test_adapter_pairing_keeps_history_and_uses_open_talent_ids(self):
        build = PlaytestBuild(label="Test", source_revision="test", adapter="awakening-5", ruleset="alignment-6")
        build.clean_fields(exclude=["project"])
        build._importing = True  # Explicit historical configuration validation.
        build.clean()
        self.assertEqual(get_adapter("awakening-5").SUMMARY_VERSION, "awakening-5:5")
        self.assertEqual(get_adapter("awakening-4").SUMMARY_VERSION, "awakening-4:4")
        for adapter, ruleset in (("awakening-5", "alignment-5"), ("awakening-4", "alignment-6")):
            with self.assertRaises(ValidationError):
                PlaytestBuild(adapter=adapter, ruleset=ruleset).clean()

    def test_partial_snapshot_talents_cannot_disappear_from_later_yields(self):
        items = deepcopy(stream(["partial.json"]))
        sid, snapshot = items[-1]
        later = deepcopy(snapshot)
        later.update(sequence=4, game_month=84)
        later["data"]["yields"] = {"congregation": 6, "unknown_talent": 0}
        with self.assertRaises(ContractViolation):
            validate_stream([*items, (sid, later)], "partial")


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class Awakening5ReceiverTests(LabFixture):
    def setUp(self):
        PlaytestBuild.objects.filter(pk=self.build.pk).update(adapter="awakening-5", ruleset="alignment-6")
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

    def test_out_of_order_ingestion_persisted_summary_views_export_and_idempotency(self):
        for name in ("batch-03.json", "batch-01.json", "batch-02.json"):
            response = self.send(name)
            self.assertEqual(response.status_code, 201, response.content)
        run = PlaytestRun.objects.get()
        self.assertTrue(run.summary["complete"])
        self.assertEqual(run.summary_version, "awakening-5:5")
        self.assertEqual(run.summary["rite_halted_count"], 2)
        count = PlaytestEvent.objects.count()
        self.assertEqual(self.send("batch-03.json").status_code, 200)
        self.assertEqual(PlaytestEvent.objects.count(), count)
        self.client.force_login(self.reader)
        for name, args in (
            ("run", [self.lab.pk, self.round.pk, run.pk]),
            ("review_round", [self.lab.pk, self.round.pk]),
        ):
            response = self.client.get(reverse("playtests:" + name, args=args))
            for text in ("Capstones invoked", "Halted rite", "Yield per talent", "world_forgets"):
                self.assertContains(response, text)
            self.assertNotContains(response, "Doctrine")
        response = self.client.get(reverse("playtests:run_export", args=[self.lab.pk, self.round.pk, run.pk]))
        self.assertContains(response, '"telemetry_v5": true')

    def test_invalid_payload_does_not_persist_a_run(self):
        self.assertEqual(self.send("missing-yields.json").status_code, 422)
        self.assertFalse(PlaytestRun.objects.exists())

    def test_forgotten_threats_close_without_ignored_losses_and_render(self):
        self.assertEqual(self.send("forgotten.json").status_code, 201)
        run = PlaytestRun.objects.get()
        self.client.force_login(self.reader)
        response = self.client.get(reverse("playtests:run", args=[self.lab.pk, self.round.pk, run.pk]))
        self.assertContains(response, "Forgotten")
        self.assertNotContains(response, "Offerings")
        self.assertEqual(sum(row["forgotten"] for row in run.summary["threats"]), 1)
        self.assertEqual(sum(row["ignored"] for row in run.summary["threats"]), 0)
        self.assertEqual(sum(row["resolved"] for row in run.summary["threats"]), 1)
