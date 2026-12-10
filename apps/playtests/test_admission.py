"""Only eligible collection traffic may spend tenant and shared rate windows."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from .adapters import ADAPTERS, descriptor
from .contract import ROOT, compact, validate_bytes
from .errors import ContractViolation
from .models import PlaytestBudget, PlaytestRateWindow
from .policy import limits
from .tests import LabFixture, create_build

ENDPOINT = "/api/playtests/v1/batches/"


@override_settings(
    PLAYTESTS_COLLECTION_ENABLED=True, PLAYTESTS_ALLOWED_ORIGINS=["https://game.example", "https://other.example"]
)
class AdmissionTests(LabFixture):
    def setUp(self):
        self.round.collection_paused = False
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.browser_origin = "https://game.example"
        self.round.save()
        self.round.open()
        self.body = json.loads((ROOT / "v1/fixtures/new-run.json").read_text())
        self.body.update(
            collection_id=str(self.round.collection_id), round_id=str(self.round.pk), build_id=str(self.build.pk)
        )

    def post(self, body=None, **headers):
        return self.client.post(
            ENDPOINT, compact(self.body if body is None else body), content_type="application/json", **headers
        )

    def assert_rejected_without_windows(self, status, error, **headers):
        response = self.post(**headers)
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.json(), {"error": error})
        self.assertFalse(PlaytestRateWindow.objects.exists())

    def test_invalid_unknown_and_mismatched_batches_spend_no_window(self):
        self.assertEqual(self.client.post(ENDPOINT, "{", content_type="application/json").status_code, 400)
        for field in ("collection_id", "round_id", "build_id"):
            with self.subTest(field=field):
                old = self.body[field]
                self.body[field] = str(uuid.uuid4())
                self.assert_rejected_without_windows(404, "collection_unavailable")
                self.body[field] = old
        body = json.loads((ROOT / "awakening-6/fixtures/partial.json").read_text())
        body.update(
            collection_id=self.body["collection_id"], round_id=self.body["round_id"], build_id=self.body["build_id"]
        )
        response = self.post(body)
        self.assertEqual((response.status_code, response.json()["error"]), (404, "collection_unavailable"))
        self.assertFalse(PlaytestRateWindow.objects.exists())
        self.body["events"][0]["data"]["ruleset"] = "alignment-2"
        self.assert_rejected_without_windows(422, "unsupported_version")

    def test_unavailable_rounds_and_projects_spend_no_window(self):
        cases = [
            ("round", {"collection_paused": True}, 503, "collection_paused"),
            ("round", {"collection_revoked_at": timezone.now()}, 410, "collection_closed"),
            ("round", {"opened_at": None}, 503, "collection_paused"),
            (
                "round",
                {"opened_at": timezone.now() - timedelta(days=20), "closes_at": timezone.now() - timedelta(days=8)},
                410,
                "collection_closed",
            ),
            ("project", {"is_enabled": False}, 503, "collection_paused"),
            ("project", {"is_enabled": False, "is_archived": True}, 503, "collection_paused"),
        ]
        for target, values, status, error in cases:
            obj = self.round if target == "round" else self.lab
            original = {name: getattr(obj, name) for name in values}
            with self.subTest(target=target, values=values):
                type(obj).objects.filter(pk=obj.pk).update(**values)
                self.assert_rejected_without_windows(status, error)
                type(obj).objects.filter(pk=obj.pk).update(**original)

    def test_wrong_or_required_missing_origin_spends_no_window(self):
        self.assert_rejected_without_windows(403, "origin_denied", HTTP_ORIGIN="https://other.example")
        self.assert_rejected_without_windows(403, "origin_denied", HTTP_ORIGIN="https://denied.example")
        type(self.round).objects.filter(pk=self.round.pk).update(require_browser_origin=True)
        self.assert_rejected_without_windows(403, "origin_denied")

    def test_retired_adapter_and_preflight_spend_no_window(self):
        original = descriptor("awakening-1")
        with patch.dict(ADAPTERS, {original.name: replace(original, status="retired")}):
            self.assert_rejected_without_windows(422, "unsupported_version")
        response = self.client.options(
            ENDPOINT, HTTP_ORIGIN="https://game.example", HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST"
        )
        self.assertEqual(response.status_code, 204)
        self.assertFalse(PlaytestRateWindow.objects.exists())

    @override_settings(
        PLAYTESTS_INGESTION_LIMITS={"requests_per_project_per_minute": 1, "requests_global_per_minute": 2}
    )
    def test_project_throttle_cannot_consume_remaining_global_capacity(self):
        self.assertEqual(self.post().status_code, 201)
        for _ in range(5):
            response = self.post()
            self.assertEqual((response.status_code, response.json()["error"]), (429, "quota_exceeded"))
        self.assertEqual(PlaytestRateWindow.objects.get(pk="global").count, 1)
        self.assertEqual(PlaytestRateWindow.objects.get(pk=f"project:{self.lab.pk}").count, 1)
        # An independent tenant can still reach ingestion after this project's denials.
        type(self.other_lab).objects.filter(pk=self.other_lab.pk).update(is_enabled=True)
        type(self.other_round).objects.filter(pk=self.other_round.pk).update(
            opened_at=timezone.now() - timedelta(hours=1),
            closes_at=timezone.now() + timedelta(days=1),
            collection_paused=False,
        )
        other = deepcopy(self.body)
        other.update(
            collection_id=str(self.other_round.collection_id),
            round_id=str(self.other_round.pk),
            build_id=str(self.other_build.pk),
        )
        self.assertEqual(self.post(other).status_code, 201)
        self.assertEqual(PlaytestRateWindow.objects.get(pk="global").count, 2)

    def test_exhausted_daily_and_retained_budgets_spend_no_window(self):
        configured = limits()
        cases = (
            ("daily_events", "max_project_events_per_day"),
            ("daily_bytes", "max_project_payload_bytes_per_day"),
            ("retained_events", "max_project_retained_events"),
            ("retained_bytes", "max_project_retained_payload_bytes"),
        )
        for field, ceiling in cases:
            for excess in (0, 1):
                with self.subTest(field=field, excess=excess):
                    PlaytestBudget.objects.filter(project=self.lab).update(
                        daily_events=0,
                        daily_bytes=0,
                        retained_events=0,
                        retained_bytes=0,
                        quota_day=timezone.now().date(),
                    )
                    PlaytestBudget.objects.filter(project=self.lab).update(**{field: configured[ceiling] + excess})
                    self.assert_rejected_without_windows(429, "quota_exceeded")

    def test_yesterdays_daily_budget_does_not_block_today(self):
        PlaytestBudget.objects.filter(project=self.lab).update(
            daily_events=limits()["max_project_events_per_day"], quota_day=timezone.now().date() - timedelta(days=1)
        )
        self.assertEqual(self.post().status_code, 201)

    @skipUnless(connection.vendor == "postgresql", "PostgreSQL tenant fairness verification")
    def test_two_projects_at_default_ceiling_leave_capacity_for_third_tenant(self):
        now = timezone.now()
        type(self.other_lab).objects.filter(pk=self.other_lab.pk).update(is_enabled=True)
        type(self.third_lab).objects.filter(pk=self.third_lab.pk).update(is_enabled=True)
        third_build = create_build(project=self.third_lab, label="Third", source_revision="third")
        third_round = type(self.round).objects.create(build=third_build, label="Third", question="Fairness?")
        rounds = (self.round, self.other_round, third_round)
        for round_ in rounds:
            type(round_).objects.filter(pk=round_.pk).update(
                collection_paused=False, opened_at=now - timedelta(hours=1), closes_at=now + timedelta(days=1)
            )
        with patch("django.utils.timezone.now", return_value=now):
            for round_ in rounds[:2]:
                body = deepcopy(self.body)
                body.update(
                    collection_id=str(round_.collection_id), round_id=str(round_.pk), build_id=str(round_.build_id)
                )
                for _ in range(120):
                    body.update(run_id=str(uuid.uuid4()), batch_id=str(uuid.uuid4()))
                    response = self.post(body)
                    self.assertEqual(response.status_code, 201, response.content)
                self.assertEqual(self.post(body).status_code, 429)
            body.update(
                collection_id=str(third_round.collection_id), round_id=str(third_round.pk), build_id=str(third_build.pk)
            )
            self.assertEqual(self.post(body).status_code, 201)
        self.assertEqual(PlaytestRateWindow.objects.get(pk="global").count, 241)
        for round_ in rounds[:2]:
            self.assertEqual(PlaytestRateWindow.objects.get(pk=f"project:{round_.build.project_id}").count, 120)

    def test_order_is_project_then_global_then_run(self):
        from .rates import consume_rate

        with patch("apps.playtests.receiver.consume_rate", wraps=consume_rate) as consume:
            self.assertEqual(self.post().status_code, 201)
        self.assertEqual(
            [call.args[0] for call in consume.call_args_list],
            [f"project:{self.lab.pk}", "global", f"run:{self.lab.pk}:{self.body['run_id']}"],
        )


class AdmissionPolicyTests(SimpleTestCase):
    def test_global_ceiling_must_exceed_project_ceiling(self):
        for overrides in (
            {"requests_global_per_minute": 120},
            {"requests_global_per_minute": 1},
            {"requests_global_per_minute": 2, "requests_per_project_per_minute": 2},
        ):
            with (
                self.subTest(overrides=overrides),
                override_settings(PLAYTESTS_INGESTION_LIMITS=overrides),
                self.assertRaises(ImproperlyConfigured),
            ):
                limits()
        with override_settings(
            PLAYTESTS_INGESTION_LIMITS={"requests_global_per_minute": 2, "requests_per_project_per_minute": 1}
        ):
            self.assertEqual(limits()["requests_global_per_minute"], 2)


class ContractStateBoundsTests(SimpleTestCase):
    def test_capstones_are_bounded_across_batches_for_partial_and_gapped_runs(self):
        for name in ("awakening-5", "awakening-6"):
            adapter = descriptor(name)
            fixture = json.loads((ROOT / name / "fixtures/too-many-capstones.json").read_text())
            for coverage in ("partial", "from_start"):
                # A gap removes complete-prefix ownership knowledge; it must not remove the cap.
                state = adapter.start_state(coverage)
                events = deepcopy(fixture["events"][-7:])
                for event in events[:6]:
                    # Feed one event per delivery and restore JSON state between deliveries.
                    state.validate([(fixture["session_id"], event)])
                    state.summarize([(fixture["session_id"], event)])
                    stream, summary = state.dump()
                    state = adapter.resume_state(
                        coverage, json.loads(json.dumps(stream)), json.loads(json.dumps(summary))
                    )
                self.assertEqual(len(state.stream.observed["invocations"]), 6)
                self.assertEqual(len(state.result()["capstone_invocations"]), 6)
                with self.assertRaisesRegex(ContractViolation, "content_conflict"):
                    state.validate([(fixture["session_id"], events[6])])

    def test_partial_snapshot_names_and_later_talents_share_one_six_talent_bound(self):
        for name in ("awakening-5", "awakening-6"):
            fixture = json.loads((ROOT / name / "fixtures/partial.json").read_text())
            snapshot = fixture["events"][-1]
            snapshot["data"].update(talents=6, yields={f"observed_{i}": 0 for i in range(6)})
            state = descriptor(name).start_state("partial")
            items = [(fixture["session_id"], event) for event in fixture["events"]]
            state.validate(items)
            state.summarize(items)
            self.assertEqual(len(state.stream.known), 6)
            self.assertEqual(len(state.summary.yields), 6)
            talent = deepcopy(snapshot)
            talent.update(sequence=4, event_id=str(uuid.uuid4()), type="talent_taken")
            talent["data"] = {
                "talent": "seventh",
                "branch": "congregation",
                "tier": 1,
                "slot": 1,
                "spent": {"influence": 0, "dread": 0, "followers": 0},
            }
            # Its event schema is valid; the cumulative stream domain is exhausted.
            validate_bytes(compact({**fixture, "events": [talent]}))
            with self.assertRaisesRegex(ContractViolation, "content_conflict"):
                state.validate([(fixture["session_id"], talent)])

    def test_madness_dread_accepts_ceiling_and_rejects_oversized_finite_value(self):
        fixture = json.loads((ROOT / "awakening-6/fixtures/partial.json").read_text())
        snapshot = fixture["events"][-1]
        snapshot["data"]["madness_dread"] = 1_000_000_000
        validate_bytes(compact(fixture))
        for value in (1_000_000_001, 1e308):
            snapshot["data"]["madness_dread"] = value
            with self.assertRaisesRegex(ValueError, "schema_invalid"):
                validate_bytes(compact(fixture))
