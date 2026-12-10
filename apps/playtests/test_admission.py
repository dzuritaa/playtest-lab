"""Only eligible collection traffic may spend tenant and shared rate windows."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from . import retention
from .adapters import ADAPTERS, descriptor
from .contract import ROOT, InvalidJSON, compact, validate_bytes
from .errors import ContractViolation
from .ingestion import receive_batch
from .models import PlaytestBudget, PlaytestErasure, PlaytestProject, PlaytestRateWindow, PlaytestRun, PlaytestTester
from .policy import DEFAULTS, ingestion_policy_check, limits
from .retention import PurgeRefused, apply_erasures, operator_purge, purge, tester_erasure_hash
from .test_ingestion import FIXTURES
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
        PLAYTESTS_INGESTION_LIMITS={
            "requests_reserved_per_project_per_minute": 1,
            "requests_per_project_per_minute": 1,
            "requests_global_per_minute": 2,
        }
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
            PLAYTESTS_INGESTION_LIMITS={
                "requests_global_per_minute": 2,
                "requests_reserved_per_project_per_minute": 1,
                "requests_per_project_per_minute": 1,
            }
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


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class PrivacyPolicyTests(LabFixture):
    def setUp(self):
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.collection_paused = False
        self.round.save()
        self.round.open()
        self.body = json.loads((FIXTURES / "new-run.json").read_text())
        self.body.update(
            collection_id=str(self.round.collection_id), round_id=str(self.round.pk), build_id=str(self.build.pk)
        )

    def post(self, body=None):
        return self.client.post(ENDPOINT, compact(body or self.body), content_type="application/json")

    def test_erasure_blocks_retry_and_new_run_before_any_write_or_rate_admission(self):
        self.assertEqual(self.post().status_code, 201)
        operator_purge(reason="player_request", tester_id=self.body["tester_id"], operator=self.operator, apply=True)
        for body in (self.body, {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}):
            with CaptureQueriesContext(connection) as queries, patch("apps.playtests.receiver.consume_rate") as rate:
                response = self.post(body)
            self.assertEqual((response.status_code, response.json()), (410, {"error": "tester_erased"}))
            self.assertNotIn("Retry-After", response)
            rate.assert_not_called()
            self.assertFalse(any(q["sql"].lstrip().split()[0] in {"INSERT", "UPDATE", "DELETE"} for q in queries))
        self.assertFalse(PlaytestRun.objects.exists())
        self.assertFalse(PlaytestTester.objects.exists())
        self.assertEqual(PlaytestBudget.objects.get(project=self.lab).retained_bytes, 0)
        # Erasures are round-scoped, and expired ledger entries do not block admission.
        entry = PlaytestErasure.objects.get()
        entry.expires_at = timezone.now() - timedelta(seconds=1)
        entry.save()
        self.assertEqual(self.post().status_code, 201)

    def test_player_request_requires_tester_in_domain_and_command(self):
        self.assertEqual(self.post().status_code, 201)
        run = PlaytestRun.objects.get()
        for scope in ({"run_pk": run.pk}, {"round_id": self.round.pk}):
            with self.assertRaisesMessage(PurgeRefused, "player_request_requires_--tester"):
                operator_purge(reason="player_request", **scope)
        for scope in ({"run": run.pk}, {"round": self.round.pk}):
            with self.assertRaisesMessage(CommandError, "--tester"):
                call_command("purge_playtest_telemetry", reason="player_request", **scope)
        self.assertEqual(PlaytestRun.objects.count(), 1)

    def test_indexed_erasure_selection_and_remaining_count_do_not_materialize_testers_or_backlog(self):
        for _ in range(12):
            receive_batch({**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())})
        tester = PlaytestTester.objects.get()
        self.assertEqual(tester.erasure_hash, tester_erasure_hash(self.round.pk, self.body["tester_id"]))
        PlaytestErasure.objects.create(
            round=self.round,
            tester_hash=tester.erasure_hash,
            reason="player_request",
            expires_at=timezone.now() + timedelta(days=180),
        )
        with CaptureQueriesContext(connection) as initial:
            first = purge(limit=1)
        # Thousands of unrelated testers must never cause Python hashing or row iteration.
        unrelated = []
        for _ in range(2000):
            client_id = uuid.uuid4()
            unrelated.append(
                PlaytestTester(
                    round=self.round, client_id=client_id, erasure_hash=tester_erasure_hash(self.round.pk, client_id)
                )
            )
        PlaytestTester.objects.bulk_create(unrelated)
        with (
            patch("apps.playtests.retention.tester_erasure_hash", side_effect=AssertionError("Python scan")),
            patch("apps.playtests.retention._erased_run_pairs", wraps=retention._erased_run_pairs) as pairs,
            CaptureQueriesContext(connection) as grown,
        ):
            second = purge(limit=1)
        self.assertEqual(len(initial), len(grown))
        self.assertEqual(
            (first["selected_runs"], second["selected_runs"], second["erasure_runs_remaining"]), (1, 1, 12)
        )
        self.assertTrue(all(call.kwargs["limit"] == 1 for call in pairs.call_args_list))
        matching = [q["sql"] for q in grown if "playtesttester" in q["sql"] and "playtesterasure" in q["sql"]]
        self.assertTrue(any("COUNT(*)" in sql for sql in matching))
        self.assertTrue(any("LIMIT 1" in sql for sql in matching))
        self.assertTrue(all("JOIN" in sql for sql in matching))
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("ANALYZE playtests_playtesttester")
                cursor.execute("ANALYZE playtests_playtesterasure")
                cursor.execute("ANALYZE playtests_playtestround")
            plan = json.loads(retention._matching_erased_testers(timezone.now()).explain(format="json", analyze=True))[
                0
            ]["Plan"]

            def tester_scans(node):
                if node.get("Relation Name") == "playtests_playtesttester":
                    yield node
                for child in node.get("Plans", []):
                    yield from tester_scans(child)

            scans = list(tester_scans(plan))
            self.assertTrue(scans, plan)
            self.assertTrue(
                all(scan["Node Type"] in {"Index Scan", "Index Only Scan", "Bitmap Heap Scan"} for scan in scans), plan
            )
            self.assertTrue(all(scan["Actual Rows"] * scan["Actual Loops"] <= 1 for scan in scans), plan)
        with patch("apps.playtests.retention._erased_run_pairs", wraps=retention._erased_run_pairs) as pairs:
            restored = apply_erasures(batch_size=2)
        self.assertEqual((restored["deleted_runs"], restored["remaining_runs"]), (12, 0))
        self.assertTrue(all(call.kwargs["limit"] == 2 for call in pairs.call_args_list))

    def test_nul_comment_and_free_form_event_rejected_before_admission(self):
        for place in ("comment", "event", "key"):
            body = deepcopy(self.body)
            if place == "comment":
                body["comment"] = {"comment_id": str(uuid.uuid4()), "text": "hello\0world"}
            elif place == "event":
                # region is an allowed free-form string in the Awakening action event.
                body["events"][0]["data"]["seed"] = "bad\0seed"
            else:
                body["events"][0]["data"]["bad\0key"] = "value"
            with self.subTest(place=place), patch("apps.playtests.receiver.consume_rate") as rate:
                with self.assertRaises(InvalidJSON):
                    validate_bytes(compact(body))
                response = self.post(body)
                self.assertEqual((response.status_code, response.json()), (400, {"error": "invalid_json"}))
                rate.assert_not_called()
        self.assertFalse(PlaytestRun.objects.exists())
        self.assertFalse(PlaytestRateWindow.objects.exists())

    def test_project_rates_burst_and_budget_overrides_apply_at_admission_and_charge(self):
        self.lab.ingestion_limits = {
            "requests_per_project_per_minute": 2,
            "requests_reserved_per_project_per_minute": 1,
            "requests_per_run_burst": 1,
            "max_project_events_per_day": 5,
        }
        self.lab.save()
        self.assertEqual(limits(self.lab)["max_project_events_per_day"], 5)
        self.assertEqual(self.post().status_code, 201)
        budget = PlaytestBudget.objects.get(project=self.lab)
        self.assertEqual(budget.daily_events, 5)
        self.assertEqual(PlaytestRateWindow.objects.get(key=f"run:{self.lab.pk}:{self.body['run_id']}").tokens, 0)
        body = {**self.body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
        with patch("apps.playtests.receiver.consume_rate") as rate:
            self.assertEqual(self.post(body).status_code, 429)
            rate.assert_not_called()
        self.lab.ingestion_limits["max_project_events_per_day"] = DEFAULTS["max_project_events_per_day"] * 2
        self.lab.save()
        self.assertEqual(self.post(body).status_code, 201)
        third = {**body, "batch_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4())}
        self.assertEqual(self.post(third).status_code, 429)  # project request limit
        self.other_lab.refresh_from_db()
        self.assertEqual(limits(self.other_lab)["requests_per_project_per_minute"], 120)

    def test_project_overrides_validate_in_admin_model_and_database_checks(self):
        for invalid in (
            {"requests_global_per_minute": 4000},
            {"max_body_bytes": 100},
            {"requests_per_project_per_minute": 1200},
            {"max_project_events_per_day": True},
        ):
            self.lab.ingestion_limits = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self.lab.full_clean()
        PlaytestProject.objects.filter(pk=self.lab.pk).update(
            ingestion_limits={"requests_per_project_per_minute": 1300}
        )
        self.assertEqual(ingestion_policy_check(None, databases=["default"])[0].id, "playtests.E010")
        self.client.force_login(self.operator)
        response = self.client.get(reverse("admin:playtests_playtestproject_change", args=[self.lab.pk]))
        self.assertContains(response, "ingestion_limits")


class OperatorPolicyBoundsTests(SimpleTestCase):
    def test_policy_can_be_raised_but_wire_ceiling_and_sane_bounds_cannot(self):
        raised = {key: value * 2 for key, value in DEFAULTS.items()}
        with override_settings(PLAYTESTS_INGESTION_LIMITS=raised):
            self.assertEqual(limits()["max_project_retained_events"], 1_000_000)
            self.assertEqual(ingestion_policy_check(None), [])
        for invalid in (
            {"requests_global_per_minute": 1_000_001},
            {"cohort_limit": 100_001},
            {"max_body_bytes": 65537},
            {"max_body_bytes": 1000},
            {"page_size": 101},
            {"requests_per_project_per_minute": 5},
        ):
            with self.subTest(invalid=invalid), override_settings(PLAYTESTS_INGESTION_LIMITS=invalid):
                self.assertEqual(ingestion_policy_check(None)[0].id, "playtests.E010")
                with self.assertRaises(ImproperlyConfigured):
                    limits()
