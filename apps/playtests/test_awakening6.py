"""Alignment-7 contract, durable ingestion and observed Lab summaries."""

from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path

from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .adapters import get_adapter
from .adapters.awakening6 import RunSummary, summarize_cohort, validate_stream
from .contract import compact, validate_bytes
from .errors import ContractViolation
from .models import PlaytestBuild, PlaytestEvent, PlaytestRun
from .tests import LabFixture

FIXTURES = Path(__file__).resolve().parents[2] / "contracts/playtests/awakening-6/fixtures"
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


class Awakening6ContractTests(SimpleTestCase):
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

    def test_real_normal_and_easy_exports_preserve_madness_grace_and_rite(self):
        self.assertEqual({source["difficulty"] for source in MANIFEST["engine_streams"]}, {"normal", "easy"})
        for source in MANIFEST["engine_streams"]:
            with self.subTest(source=source["name"]):
                items = stream(source["batches"])
                self.assertEqual(len(items), source["event_count"])
                self.assertFalse(validate_stream(items, source["coverage"]))
                self.assertEqual(items[0][1]["data"]["difficulty"], source["difficulty"])
                self.assertEqual(items[0][1]["data"]["seed"], source["seed"])
                report = summary(items, source["coverage"])
                self.assertTrue(report["complete"])
                for key, expected in source["expected"].items():
                    self.assertEqual(report[key], expected, key)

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
        self.assertEqual(report["spent"], {"influence": 402.5, "dread": 55, "followers": 24})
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
                "playtests/adapters/awakening/_awakening5.html", {"telemetry": report, "cohort": cohort}
            )
            for text in ("Remates invocados", "Rito detenido", "Rendimiento por talento", "world_forgets"):
                self.assertIn(text, html)

    def test_madness_and_grace_summaries_use_received_observations(self):
        report = summary()
        self.assertEqual(report["madness_samples"], 15)
        self.assertEqual(report["madness_mean"], 50)
        self.assertEqual(report["madness_max"], 100)
        self.assertEqual(report["madness_dread_approx"], 37.5)
        self.assertEqual(report["quickened_sites_max"], 2)
        self.assertEqual(report["grace_periods_count"], 2)
        self.assertEqual(report["grace_months_total"], 10)
        self.assertEqual(sum(row["silence"] for row in report["threats"]), 1)
        self.assertTrue(report["telemetry_v5"])
        self.assertTrue(report["telemetry_v6"])

    def test_cohort_weights_regional_observations_and_preserves_unknowns(self):
        partial_items = deepcopy(stream(["partial.json"]))
        partial_items[-1][1]["data"].update(madness={"africa": 100}, madness_dread=5, quickened_sites=1)
        reports = [{**summary(), "tester_id": "a"}, {**summary(partial_items, "partial"), "tester_id": "b"}]
        cohort = summarize_cohort(reports)
        self.assertEqual(cohort["madness_mean"], 53.125)
        self.assertEqual(cohort["madness_samples"], 16)
        self.assertEqual(cohort["madness_max"], 100)
        self.assertEqual(cohort["madness_dread_approx"], 42.5)
        self.assertEqual(cohort["quickened_sites_max"], 2)
        self.assertEqual((cohort["grace_periods_count"], cohort["grace_months_total"]), (2, 10))
        empty = summarize_cohort([])
        no_photos = summary(stream(["batch-02.json"])[:1], "partial")
        for report in (empty, no_photos):
            for field in ("madness_mean", "madness_max", "madness_dread_approx", "quickened_sites_max"):
                self.assertIsNone(report[field])
            self.assertEqual(report["madness_samples"], 0)
        empty_regions = summary(stream(["partial.json"]), "partial")
        self.assertIsNone(empty_regions["madness_mean"])
        self.assertIsNone(empty_regions["madness_max"])
        self.assertEqual(empty_regions["madness_dread_approx"], 0)
        self.assertEqual(empty_regions["quickened_sites_max"], 0)
        html = render_to_string("playtests/adapters/awakening/_awakening6.html", {"telemetry": empty})
        self.assertIn("Sin datos", html)
        self.assertNotIn("None", html)

    def test_dreams_yield_is_valid_before_the_rite(self):
        items = stream(["pre-rite-dreams.json"])
        self.assertFalse(validate_stream(items, "partial"))
        report = summary(items, "partial")
        self.assertIsNone(report["rite_required"])
        self.assertEqual(next(row for row in report["talent_yields"] if row["talent"] == "dreams_of_rlyeh")["value"], 5)

    def test_contract_boundaries_and_conditional_fields(self):
        # Validation deliberately allows tuning and does not infer cult ownership.
        for madness in (0, 0.5, 100):
            batch = load("batch-01.json")
            next(e for e in batch["events"] if e["type"] == "action_performed")["data"]["madness_after"] = madness
            snapshot = next(e for e in batch["events"] if e["type"] == "month_snapshot")["data"]
            snapshot.update(madness={"africa": madness}, madness_dread=1e20, quickened_sites=8)
            validate_bytes(compact(batch))
        for response in ("counter", "silence"):
            for months in (0, 24):
                batch = load("batch-02.json")
                next(
                    e for e in batch["events"] if e["type"] == "threat_resolved" and e["data"]["response"] == response
                )["data"]["grace_months"] = months
                validate_bytes(compact(batch))
        for value in (-1, 100.1, True, "50", None):
            batch = load("batch-01.json")
            next(e for e in batch["events"] if e["type"] == "action_performed")["data"]["madness_after"] = value
            with self.subTest(madness_after=value), self.assertRaises(ValueError):
                validate_bytes(compact(batch))
        for key, value in (
            ("madness", []),
            ("madness", None),
            ("madness_dread", True),
            ("quickened_sites", -1),
            ("quickened_sites", True),
        ):
            batch = load("batch-01.json")
            next(e for e in batch["events"] if e["type"] == "month_snapshot")["data"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                validate_bytes(compact(batch))

    def test_madness_and_grace_render_in_run_and_cohort(self):
        for report, cohort in ((summary(), False), (summarize_cohort([{**summary(), "tester_id": "a"}]), True)):
            html = render_to_string(
                "playtests/adapters/awakening/_awakening6.html", {"telemetry": report, "cohort": cohort}
            )
            for text in (
                "Madness media observada",
                "Madness máxima observada",
                "Dread de Madness acumulado (aproximación)",
                "Máximo de sitios acelerados",
                "Respiros otorgados observados",
                "10 meses concedidos",
            ):
                self.assertIn(text, html)
        # Historical adapters never acquire v6 labels or fabricated values.
        self.assertEqual(
            render_to_string("playtests/adapters/awakening/_awakening6.html", {"telemetry": {}}).strip(), ""
        )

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
        build = PlaytestBuild(label="Test", source_revision="test", adapter="awakening-6", ruleset="alignment-7")
        build.clean_fields(exclude=["project"])
        build.clean()
        self.assertEqual(get_adapter("awakening-6").SUMMARY_VERSION, "awakening-6:1")
        self.assertEqual(get_adapter("awakening-4").SUMMARY_VERSION, "awakening-4:2")
        for adapter, ruleset in (("awakening-6", "alignment-6"), ("awakening-5", "alignment-7")):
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
class Awakening6ReceiverTests(LabFixture):
    def setUp(self):
        PlaytestBuild.objects.filter(pk=self.build.pk).update(adapter="awakening-6", ruleset="alignment-7")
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
        self.assertEqual(run.summary_version, "awakening-6:1")
        self.assertEqual(run.summary["rite_halted_count"], 2)
        self.assertEqual(run.summary["madness_mean"], 50)
        self.assertEqual(run.summary["grace_months_total"], 10)
        count = PlaytestEvent.objects.count()
        self.assertEqual(self.send("batch-03.json").status_code, 200)
        self.assertEqual(PlaytestEvent.objects.count(), count)
        self.client.force_login(self.reader)
        for name, args in (
            ("run", [self.lab.pk, self.round.pk, run.pk]),
            ("review_round", [self.lab.pk, self.round.pk]),
        ):
            response = self.client.get(reverse("playtests:" + name, args=args))
            for text in (
                "Remates invocados",
                "Rito detenido",
                "Rendimiento por talento",
                "world_forgets",
                "Madness y respiros",
                "10 meses concedidos",
            ):
                self.assertContains(response, text)
            self.assertNotContains(response, "Doctrina")
        response = self.client.get(reverse("playtests:run_export", args=[self.lab.pk, self.round.pk, run.pk]))
        exported = response.json()
        self.assertTrue(exported["summary"]["telemetry_v6"])
        self.assertEqual(exported["summary"]["madness_mean"], 50.0)
        self.assertEqual(exported["summary"]["grace_months_total"], 10)

    def test_invalid_payload_does_not_persist_a_run(self):
        for name in (
            "missing-yields.json",
            "negative-madness.json",
            "unknown-madness-region.json",
            "madness-after-on-recruit.json",
            "grace-on-scatter.json",
            "grace-on-ignored.json",
            "negative-madness-dread.json",
            "wrong-ruleset.json",
        ):
            with self.subTest(name=name):
                self.assertEqual(self.send(name).status_code, 422)
                self.assertFalse(PlaytestRun.objects.exists())

    def test_forgotten_threats_close_without_ignored_losses_and_render(self):
        self.assertEqual(self.send("forgotten.json").status_code, 201)
        run = PlaytestRun.objects.get()
        self.client.force_login(self.reader)
        response = self.client.get(reverse("playtests:run", args=[self.lab.pk, self.round.pk, run.pk]))
        self.assertContains(response, "Olvidada")
        self.assertContains(response, "Olvidadas")
        self.assertNotContains(response, "Ofrendas")
        self.assertEqual(sum(row["forgotten"] for row in run.summary["threats"]), 1)
        self.assertEqual(sum(row["ignored"] for row in run.summary["threats"]), 0)
        self.assertEqual(sum(row["resolved"] for row in run.summary["threats"]), 1)
