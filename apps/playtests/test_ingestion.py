from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from datetime import timezone as datetime_timezone
import json
from pathlib import Path
from threading import Barrier, Event
from types import ModuleType
from unittest import skipUnless
from unittest.mock import patch
import uuid

from django.db import DatabaseError, close_old_connections, connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from jsonschema import Draft202012Validator, FormatChecker

from .adapters import ADAPTERS
from .errors import ContractViolation, IngestionError
from .ingestion import six_months_after
from .models import (
    PlaytestBudget,
    PlaytestComment,
    PlaytestEvent,
    PlaytestProject,
    PlaytestRateWindow,
    PlaytestReceipt,
    PlaytestRound,
    PlaytestRun,
    PlaytestSession,
    PlaytestTester,
)
from .rates import cleanup_rate_windows, consume_rate
from .tests import (
    LabFixture,
    create_build,
    healthy_purge,
    standard_batch,
    standard_event,
    standard_resumed_batch,
    starter_adapter,
)

V1_CONTRACTS = Path(__file__).resolve().parents[2] / "contracts/playtests/v1"
ORIGIN = "https://build.example.invalid"
ENDPOINT = "/api/playtests/v1/batches/"


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True, PLAYTESTS_ALLOWED_ORIGINS=[ORIGIN])
class ReceiverTests(LabFixture):
    receipt_schema = json.loads((V1_CONTRACTS / "receipt.schema.json").read_text())
    errors_catalog = json.loads((V1_CONTRACTS / "errors.json").read_text())

    def assert_response_contract(self, response):
        if response.status_code in (200, 201):
            Draft202012Validator(self.receipt_schema, format_checker=FormatChecker()).validate(response.json())
            self.assertTrue(response.json()["run_expires_at"].endswith("Z"))
        else:
            body = response.json()
            self.assertEqual(set(body), {"error"})
            if response.status_code == 409 and body["error"] in ("event_after_finish", "duplicate_run_start"):
                self.assertNotIn("Retry-After", response)
                return
            contract = self.errors_catalog[body["error"]]
            self.assertIn(response.status_code, contract["statuses"])
            self.assertEqual("Retry-After" in response, contract["retry_after"])
            if contract["retry_after"]:
                self.assertGreater(int(response["Retry-After"]), 0)

    def test_receipts_and_every_error_code_follow_response_contract(self):
        first = self.post()
        self.assertEqual(first.status_code, 201)
        retry = self.post()
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json(), first.json())
        # Inject domain/storage failures at the receiver boundary to exercise its
        # HTTP serialization for every code, including optional starter conflicts.
        for code, contract in self.errors_catalog.items():
            with self.subTest(code=code):
                status = 503 if code == "storage_unavailable" else contract["statuses"][0]
                if code == "storage_unavailable":
                    error = DatabaseError("private SQL")
                elif code in ("content_conflict", "session_conflict", "clock_reversal"):
                    error = ContractViolation(code, "conflict")
                elif code == "schema_invalid":
                    error = ContractViolation("adapter_private_reason", "invalid")
                elif code == "payload_too_large":
                    error = ContractViolation("event_too_large", "too_large")
                else:
                    error = IngestionError(code, status, 30 if contract["retry_after"] else None)
                with patch("apps.playtests.receiver.load_batch", side_effect=error):
                    response = self.post()
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json(), {"error": code})

    def setUp(self):
        self.round.closes_at = timezone.now() + timedelta(days=2)
        self.round.browser_origin = ORIGIN
        self.round.collection_paused = False
        self.round.save()
        self.round.open()
        self.client = Client(enforce_csrf_checks=True)

    def payload(self, name="new-run"):
        base = standard_batch(self.round)
        if name == "new-run":
            return base
        if name == "resumed-run":
            return standard_resumed_batch(base)
        if name == "partial-run":
            return standard_batch(
                self.round,
                coverage="partial",
                events=[standard_event(3, "checkpoint", ms=2000, data={"name": "movement"})],
            )
        if name == "comment-run":
            resumed = standard_resumed_batch(base)
            return {
                **resumed,
                "batch_id": "00000000-0000-4000-8000-000000000021",
                "comment": {
                    "comment_id": "00000000-0000-4000-8000-000000009999",
                    "text": "The controls felt clear.",
                },
            }
        raise ValueError(f"Unknown fixture name: {name}")

    def post(self, payload=None, **headers):
        response = self.client.post(
            ENDPOINT, json.dumps(payload or self.payload()), content_type="application/json", **headers
        )
        self.assert_response_contract(response)
        return response

    def test_confirmed_receipt_means_events_are_persisted(self):
        response = self.post(HTTP_ORIGIN=ORIGIN)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["accepted_events"], 5)
        self.assertEqual(PlaytestEvent.objects.count(), 5)
        self.assertTrue(PlaytestReceipt.objects.filter(pk=response.json()["receipt_id"]).exists())

    def test_start_event_ruleset_must_match_the_build(self):
        from tempfile import TemporaryDirectory

        from apps.playtests.adapters import starter

        module = ModuleType("pinned_starter_adapter")
        for attr in ("SUMMARY_VERSION", "validate_batch", "validate_stream", "RunSummary", "summarize_cohort"):
            setattr(module, attr, getattr(starter, attr))
        setattr(module, "ruleset_of", lambda event: event["data"].get("ruleset") if event["type"] == "ping" else None)
        with TemporaryDirectory() as folder:
            schema = json.loads((V1_CONTRACTS.parent / "starter/batch.schema.json").read_text())
            schema["$id"] = "urn:playtest-lab:pinned-1"
            schema["properties"]["adapter"]["const"] = "pinned-1"
            schema["properties"]["events"]["items"]["properties"]["data"] = {
                "type": "object",
                "properties": {"ruleset": {"type": "string"}},
                "additionalProperties": False,
            }
            schema_path = Path(folder) / "batch.schema.json"
            schema_path.write_text(json.dumps(schema))
            adapter = replace(
                starter_adapter("pinned-1", "rules-1"),
                module=module,
                schema_path=schema_path,
                rulesets=("rules-1", "rules-2"),
            )
            with patch.dict(ADAPTERS, {adapter.name: adapter}):
                build = create_build(
                    project=self.lab, label="Pinned", source_revision="pinned", adapter=adapter.name, ruleset="rules-1"
                )
                round_ = PlaytestRound.objects.create(
                    build=build,
                    label="Pinned round",
                    question="Ruleset check?",
                    is_test=True,
                    collection_paused=False,
                    browser_origin=ORIGIN,
                    closes_at=timezone.now() + timedelta(days=2),
                )
                round_.open()
                body = json.loads((V1_CONTRACTS.parent / "starter/batch.json").read_text())
                body.update(
                    adapter=adapter.name,
                    collection_id=str(round_.collection_id),
                    build_id=str(build.pk),
                    round_id=str(round_.pk),
                )
                body["events"][0]["data"] = {"ruleset": "rules-2"}
                response = self.post(body, HTTP_ORIGIN=ORIGIN)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["error"], "unsupported_version")
                self.assertEqual(PlaytestEvent.objects.count(), 0)
                self.assertEqual(PlaytestReceipt.objects.count(), 0)
                type(build).objects.filter(pk=build.pk).update(ruleset="rules-2")
                self.assertEqual(self.post(body, HTTP_ORIGIN=ORIGIN).status_code, 201)

    def test_other_adapter_batch_is_rejected_for_mismatched_build(self):
        adapter = starter_adapter()
        with patch.dict(ADAPTERS, {adapter.name: adapter}):
            other_body = json.loads((V1_CONTRACTS.parent / "starter/batch.json").read_text())
            other_body.update(
                collection_id=str(self.round.collection_id), build_id=str(self.build.pk), round_id=str(self.round.pk)
            )
            # The fixture build is standard-1: another adapter's batch is not its round.
            self.assertEqual(self.post(other_body, HTTP_ORIGIN=ORIGIN).status_code, 404)
            # Undeclared custom actions on standard-1 are rejected.
            bad = self.payload()
            bad["events"][3]["data"]["properties"]["kind"] = "undeclared"
            self.assertEqual(self.post(bad, HTTP_ORIGIN=ORIGIN).status_code, 422)
            self.assertEqual(PlaytestEvent.objects.count(), 0)
            type(self.build).objects.filter(pk=self.build.pk).update(
                adapter=adapter.name, ruleset="starter-1", telemetry_definition={}
            )
            response = self.post(other_body, HTTP_ORIGIN=ORIGIN)
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json()["accepted_events"], len(other_body["events"]))

    def test_retry_returns_original_receipt_without_charging_new_data(self):
        payload = self.payload()
        first = self.post(payload)
        budget = PlaytestBudget.objects.get(project=self.lab)
        counts = budget.daily_events, budget.daily_bytes
        payload["events"][3]["data"]["properties"]["cost"] = 30.0
        second = self.client.post(
            ENDPOINT, json.dumps(payload, sort_keys=True, indent=3), content_type="application/json"
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json(), second.json())
        budget.refresh_from_db()
        self.assertEqual((budget.daily_events, budget.daily_bytes), counts)
        self.assertEqual(PlaytestReceipt.objects.count(), 1)

    def test_same_events_in_another_batch_are_not_duplicated(self):
        payload = self.payload()
        self.assertEqual(self.post(payload).status_code, 201)
        payload["batch_id"] = str(uuid.uuid4())
        response = self.post(payload)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["accepted_events"], 0)
        self.assertEqual(PlaytestEvent.objects.count(), 5)
        self.assertEqual(PlaytestBudget.objects.get(project=self.lab).daily_events, 5)

    def test_batch_and_event_content_conflicts_never_overwrite(self):
        payload = self.payload()
        self.post(payload)
        payload["events"][3]["data"]["properties"]["cost"] = 31
        self.assertEqual(self.post(payload).status_code, 409)
        payload["batch_id"] = str(uuid.uuid4())
        self.assertEqual(self.post(payload).status_code, 409)
        payload["events"][3]["event_id"] = str(uuid.uuid4())
        self.assertEqual(self.post(payload).status_code, 409)
        self.assertEqual(PlaytestEvent.objects.count(), 5)
        self.assertEqual(PlaytestReceipt.objects.count(), 1)
        self.assertEqual(PlaytestEvent.objects.get(sequence=4).payload["data"]["properties"]["cost"], 30)

    def test_out_of_order_batches_fill_gaps_and_preserve_run_and_sessions(self):
        last = self.post(self.payload("resumed-run"))
        self.assertEqual(last.status_code, 201)
        run = PlaytestRun.objects.get()
        self.assertTrue(run.has_gaps)
        expiry = run.expires_at
        self.assertEqual(self.post().status_code, 201)
        run.refresh_from_db()
        self.assertFalse(run.has_gaps)
        self.assertEqual(run.expires_at, expiry)
        self.assertEqual(list(run.events.values_list("sequence", flat=True)), list(range(1, 11)))
        self.assertEqual(run.sessions.count(), 2)

    def test_first_batch_can_be_partial_without_inventing_start(self):
        self.assertEqual(self.post(self.payload("partial-run")).status_code, 201)
        self.assertEqual(PlaytestRun.objects.get().coverage, "partial")
        self.assertFalse(PlaytestEvent.objects.filter(payload__type="run_started").exists())

    def test_multi_batch_run_is_accepted_without_gaps(self):
        events = [standard_event(1, "run_started", ms=0)]
        for seq in range(2, 122):
            events.append(standard_event(seq, "checkpoint", ms=(seq - 1) * 100, data={"name": "movement"}))
        events.append(standard_event(122, "run_finished", ms=12200, data={"outcome": "completed"}))
        run_id = str(uuid.uuid4())
        session_id = str(uuid.uuid4())
        for index, start in enumerate(range(0, len(events), 32), start=1):
            with self.subTest(batch=index):
                batch = standard_batch(
                    self.round,
                    run_id=run_id,
                    session_id=session_id,
                    batch_id=str(uuid.uuid4()),
                    events=events[start : start + 32],
                )
                self.assertEqual(self.post(batch).status_code, 201)
        self.assertEqual(PlaytestEvent.objects.count(), 122)
        self.assertFalse(PlaytestRun.objects.get().has_gaps)

    def test_comments_are_deduplicated_and_bound_to_expiry(self):
        self.post()
        self.post(self.payload("resumed-run"))
        payload = self.payload("comment-run")
        first = self.post(payload)
        self.assertTrue(first.json()["accepted_comment"])
        self.assertEqual(first.json()["accepted_events"], 0)
        payload["batch_id"] = str(uuid.uuid4())
        second = self.post(payload)
        self.assertFalse(second.json()["accepted_comment"])
        payload["batch_id"] = str(uuid.uuid4())
        payload["comment"]["text"] = "Changed content"
        self.assertEqual(self.post(payload).status_code, 409)
        self.assertEqual(PlaytestComment.objects.count(), 1)

    def test_rollback_on_storage_failure_preserves_no_partial_records(self):
        with patch(
            "apps.playtests.ingestion.PlaytestReceipt.objects.create", side_effect=DatabaseError("sensitive SQL")
        ):
            response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"], "storage_unavailable")
        self.assertNotContains(response, "sensitive SQL", status_code=503)
        for model in (PlaytestRun, PlaytestSession, PlaytestTester, PlaytestEvent, PlaytestReceipt):
            self.assertEqual(model.objects.count(), 0)
        budget = PlaytestBudget.objects.get(project=self.lab)
        self.assertEqual(
            (budget.daily_events, budget.daily_bytes, budget.retained_events, budget.retained_bytes), (0, 0, 0, 0)
        )

    def test_build_round_tester_and_coverage_cannot_be_swapped(self):
        payload = self.payload()
        wrong = deepcopy(payload)
        wrong["build_id"] = str(self.other_build.pk)
        self.assertEqual(self.post(wrong).status_code, 404)
        self.post(payload)
        for field, value in (("tester_id", str(uuid.uuid4())), ("coverage", "partial")):
            changed = deepcopy(payload)
            changed.update(batch_id=str(uuid.uuid4()))
            changed[field] = value
            changed["events"] = changed["events"][-1:]
            self.assertEqual(self.post(changed).status_code, 409)
        self.assertEqual(PlaytestRun.objects.count(), 1)

    def test_cross_batch_clock_reversal_and_terminal_fork_are_rejected(self):
        self.post()
        payload = self.payload()
        payload["batch_id"] = str(uuid.uuid4())
        event = deepcopy(payload["events"][-1])
        event.update(event_id=str(uuid.uuid4()), sequence=6)
        event["clock"] = {key: 0 for key in event["clock"]}
        payload["events"] = [event]
        self.assertEqual(self.post(payload).status_code, 409)
        self.assertEqual(self.post(self.payload("resumed-run")).status_code, 201)
        event.update(event_id=str(uuid.uuid4()), sequence=11)
        event["clock"] = {"elapsed_ms": 1, "planning_ms": 1, "simulation_ms": 0, "background_ms": 0, "excluded_ms": 0}
        payload.update(batch_id=str(uuid.uuid4()), session_id=str(uuid.uuid4()))
        self.assertEqual(self.post(payload).status_code, 409)

    def test_late_gap_fill_revalidates_previously_received_state(self):
        payload = self.payload()
        payload["events"] = payload["events"][3:]
        self.assertEqual(self.post(payload).status_code, 201)
        fill = self.payload()
        fill["batch_id"] = str(uuid.uuid4())
        fill["events"] = fill["events"][:3]
        fill["events"][2]["clock"].update(planning_ms=7000, elapsed_ms=9000)
        self.assertEqual(self.post(fill).status_code, 409)
        self.assertEqual(PlaytestEvent.objects.count(), 2)

    def test_project_archive_origin_lock_and_duplicate_start_rejection(self):
        self.lab.is_enabled = False
        self.lab.is_archived = True
        self.lab.save()
        self.assertEqual(self.post().status_code, 503)
        self.lab.is_archived = False
        self.lab.is_enabled = True
        self.lab.save()
        self.round.browser_origin = "https://other.example.invalid"
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            self.round.save()
        self.post()
        duplicate_start = self.payload()
        duplicate_start.update(batch_id=str(uuid.uuid4()), session_id=str(uuid.uuid4()))
        duplicate_start["events"] = [standard_event(6, "run_started", ms=0)]
        self.assertEqual(self.post(duplicate_start).status_code, 409)
        resumed = self.payload("resumed-run")
        self.assertEqual(self.post(resumed).status_code, 201)
        after_finish = self.payload()
        after_finish.update(batch_id=str(uuid.uuid4()))
        after_finish["events"] = [standard_event(11, "checkpoint", ms=5000, data={"name": "finish"})]
        self.assertEqual(self.post(after_finish).status_code, 409)

    def test_expired_runs_and_purged_runs_are_not_recreated(self):
        self.post()
        PlaytestRun.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.post().status_code, 410)
        PlaytestRun.objects.all().delete()
        now = timezone.now()
        PlaytestRound.objects.filter(pk=self.round.pk).update(
            opened_at=now - timedelta(days=20), closes_at=now - timedelta(days=8)
        )
        self.assertEqual(self.post().status_code, 410)
        self.assertEqual(PlaytestRun.objects.count(), 0)

    def test_pause_revoke_and_project_archive_stop_receiving(self):
        self.round.collection_paused = True
        self.round.save()
        self.assertEqual(self.post().status_code, 503)
        self.round.collection_paused = False
        self.round.save()
        self.round.revoke()
        self.assertEqual(self.post().status_code, 410)

    @override_settings(PLAYTESTS_INGESTION_LIMITS={"max_project_events_per_day": 4})
    def test_quota_rejection_is_atomic_and_retry_after_is_present(self):
        response = self.post()
        self.assertEqual(response.status_code, 429)
        self.assertIn("Retry-After", response)
        self.assertEqual(PlaytestEvent.objects.count(), 0)
        self.assertEqual(PlaytestRun.objects.count(), 0)

    def test_receipts_survive_all_four_exhausted_project_quotas(self):
        original = self.post()
        self.assertEqual(original.status_code, 201)
        budget = PlaytestBudget.objects.get(project=self.lab)
        for key, value in (
            ("max_project_events_per_day", budget.daily_events),
            ("max_project_payload_bytes_per_day", budget.daily_bytes),
            ("max_project_retained_events", budget.retained_events),
            ("max_project_retained_payload_bytes", budget.retained_bytes),
        ):
            with self.subTest(ceiling=key), self.settings(PLAYTESTS_INGESTION_LIMITS={key: value}):
                PlaytestRateWindow.objects.all().delete()
                self.assertEqual(self.post().json(), original.json())
                self.assertEqual(self.post().status_code, 200)
                changed = self.payload()
                changed["comment"] = {"comment_id": str(uuid.uuid4()), "text": "changed batch"}
                self.assertEqual(self.post(changed).status_code, 409)
                new = self.payload()
                new["batch_id"] = str(uuid.uuid4())
                self.assertEqual(self.post(new).status_code, 429)
        self.assertEqual((PlaytestReceipt.objects.count(), PlaytestEvent.objects.count()), (1, 5))
        unchanged = PlaytestBudget.objects.get(project=self.lab)
        self.assertEqual(
            (unchanged.daily_events, unchanged.daily_bytes, unchanged.retained_events, unchanged.retained_bytes),
            (budget.daily_events, budget.daily_bytes, budget.retained_events, budget.retained_bytes),
        )

    def test_valid_summary_write_clears_a_previous_rebuild_failure(self):
        self.assertEqual(self.post().status_code, 201)
        run = PlaytestRun.objects.get()
        PlaytestRun.objects.filter(pk=run.pk).update(rebuild_failed_at=timezone.now(), rebuild_error="old failure")
        body = self.payload("resumed-run")
        self.assertEqual(self.post(body).status_code, 201)
        run.refresh_from_db()
        self.assertEqual((run.rebuild_failed_at, run.rebuild_error), (None, ""))

    def test_retained_bytes_quota_and_receipt_limit_are_enforced(self):
        with self.settings(PLAYTESTS_INGESTION_LIMITS={"max_project_retained_payload_bytes": 1}):
            self.assertEqual(self.post().status_code, 429)
        self.assertEqual(self.post().status_code, 201)
        other = self.payload()
        other["batch_id"] = str(uuid.uuid4())
        with self.settings(PLAYTESTS_INGESTION_LIMITS={"max_receipts_per_run": 1}):
            self.assertEqual(self.post(other).status_code, 429)
            self.assertEqual(self.post().status_code, 200)

    def test_global_rate_excludes_invalid_json_and_project_rate_counts_retries(self):
        # The global ceiling must stay above the per-project one.
        limits = {
            "requests_global_per_minute": 2,
            "requests_reserved_per_project_per_minute": 1,
            "requests_per_project_per_minute": 1,
        }
        with self.settings(PLAYTESTS_INGESTION_LIMITS=limits):
            self.assertEqual(self.client.post(ENDPOINT, "{", content_type="application/json").status_code, 400)
            self.assertEqual(self.client.post(ENDPOINT, "{", content_type="application/json").status_code, 400)
            self.assertEqual(self.post().status_code, 201)
        PlaytestRateWindow.objects.all().delete()
        with self.settings(
            PLAYTESTS_INGESTION_LIMITS={
                "requests_reserved_per_project_per_minute": 1,
                "requests_per_project_per_minute": 1,
            }
        ):
            self.assertEqual(self.post().status_code, 200)
            self.assertEqual(self.post().status_code, 429)

    def test_run_burst_limit_counts_duplicate_requests(self):
        for _ in range(6):
            self.assertIn(self.post().status_code, (200, 201))
        self.assertEqual(self.post().status_code, 429)
        self.assertEqual(PlaytestEvent.objects.count(), 5)

    def test_preflight_has_no_credentials_and_uses_exact_origin(self):
        response = self.client.options(
            ENDPOINT,
            HTTP_ORIGIN=ORIGIN,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="content-type",
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response["Access-Control-Allow-Origin"], ORIGIN)
        self.assertNotIn("Access-Control-Allow-Credentials", response)
        self.assertEqual(PlaytestRateWindow.objects.count(), 0)
        self.assertEqual(self.post(HTTP_ORIGIN="https://evil.example.invalid").status_code, 403)
        with self.settings(PLAYTESTS_ALLOWED_ORIGINS=[ORIGIN, "https://other.example.invalid"]):
            self.assertEqual(self.post(HTTP_ORIGIN="https://other.example.invalid").status_code, 403)

    def test_only_ingestion_is_csrf_exempt_and_http_read_is_disallowed(self):
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(self.client.get(ENDPOINT).status_code, 405)
        self.assertEqual(self.client.post(reverse("login"), {"username": "x", "password": "y"}).status_code, 403)

    def test_invalid_media_json_size_version_and_fields_are_controlled(self):
        for raw, media, expected in (
            ("{", "application/json", 400),
            ('{"x":NaN}', "application/json", 400),
            ('{"x":1,"x":2}', "application/json", 400),
            ('{"x":' + "9" * 5000 + "}", "application/json", 400),
            ("x", "text/plain", 415),
            (" " * 65537, "application/json", 413),
        ):
            with self.subTest(expected=expected, media=media):
                self.assertEqual(self.client.post(ENDPOINT, raw, content_type=media).status_code, expected)
        payload = self.payload()
        payload["schema_version"] = "unsupported"
        self.assertEqual(self.post(payload).status_code, 422)
        payload = self.payload()
        payload["email"] = "not-accepted@example.invalid"
        self.assertEqual(self.post(payload).status_code, 422)
        self.assertEqual(PlaytestEvent.objects.count(), 0)

    @override_settings(PLAYTESTS_COLLECTION_ENABLED=False)
    def test_disabled_receiver_does_not_touch_database(self):
        with self.assertNumQueries(0):
            response = self.post()
        self.assertEqual(response.status_code, 503)

    def test_operational_counts_do_not_count_retries_as_new_events(self):
        from .models import PlaytestTrafficHour

        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(self.post().status_code, 200)
        row = PlaytestTrafficHour.objects.get()
        self.assertEqual(row.accepted_events, 5)
        self.assertEqual(row.duplicates, 1)
        self.assertEqual(row.posts, 2)


class RateAndExpiryTests(TestCase):
    def test_fixed_window_and_burst_refill(self):
        now = timezone.now()
        for index in range(12):
            consume_rate("fixture", 12, burst=True, now=now + timedelta(seconds=5 * index))
        with self.assertRaises(IngestionError):
            consume_rate("fixture", 12, burst=True, now=now + timedelta(seconds=59))
        consume_rate("fixture", 12, burst=True, now=now + timedelta(seconds=60))
        consume_rate("fixture", 12, burst=True, now=now + timedelta(seconds=59))
        self.assertEqual(PlaytestRateWindow.objects.get(pk="fixture").refilled_at, now + timedelta(seconds=60))

    @override_settings(PLAYTESTS_INGESTION_LIMITS={"requests_per_run_burst": 2})
    def test_operator_can_tighten_burst_capacity(self):
        now = timezone.now()
        consume_rate("tight-burst", 12, burst=True, now=now)
        consume_rate("tight-burst", 12, burst=True, now=now)
        with self.assertRaises(IngestionError):
            consume_rate("tight-burst", 12, burst=True, now=now)

    def test_cleanup_is_bounded_and_preserves_live_keys(self):
        now = timezone.now()
        PlaytestRateWindow.objects.bulk_create(
            [
                PlaytestRateWindow(
                    key=f"expired-{i}",
                    window_started_at=now - timedelta(minutes=3),
                    refilled_at=now - timedelta(minutes=3),
                    expires_at=now - timedelta(minutes=1),
                )
                for i in range(40)
            ]
        )
        consume_rate("live", 240)
        cleanup_rate_windows(now)
        self.assertEqual(PlaytestRateWindow.objects.count(), 9)
        self.assertTrue(PlaytestRateWindow.objects.filter(pk="live").exists())

    def test_expiry_uses_six_calendar_months_with_month_end_clamping(self):
        for source, expected in (
            ((2026, 8, 31), (2027, 2, 28)),
            ((2026, 10, 31), (2027, 4, 30)),
            ((2027, 8, 31), (2028, 2, 29)),
        ):
            self.assertEqual(
                six_months_after(datetime(*source, tzinfo=datetime_timezone.utc)),
                datetime(*expected, tzinfo=datetime_timezone.utc),
            )


@skipUnless(connection.vendor == "postgresql", "PostgreSQL is required for row-lock concurrency")
@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class ReceiverConcurrencyTests(TransactionTestCase):
    def setUp(self):
        from apps.registry.models import Project, Studio

        healthy_purge()
        studio = Studio.objects.create(name="Synthetic", slug="synthetic")
        project = Project.objects.create(studio=studio, title="Synthetic", slug="synthetic")
        self.lab = PlaytestProject.objects.create(project=project, is_enabled=True)
        self.build = create_build(project=self.lab, label="Synthetic", source_revision="fixture")
        self.round = PlaytestRound.objects.create(
            build=self.build,
            label="Synthetic",
            question="Fixture",
            is_test=True,
            collection_paused=False,
            closes_at=timezone.now() + timedelta(days=1),
        )
        self.round.open()
        self.body = standard_batch(self.round)

    def test_saturated_projects_cannot_take_another_projects_reservation(self):
        from apps.registry.models import Project

        from .policy import limits

        configured = limits()
        now = timezone.now()
        for index in range(10):
            project = Project.objects.create(
                studio=self.lab.project.studio, title=f"Flooded {index}", slug=f"flooded-{index}"
            )
            lab = PlaytestProject.objects.create(project=project, is_enabled=True)
            for _ in range(configured["requests_per_project_per_minute"]):
                count = consume_rate(f"project:{lab.pk}", 120, now=now)
                consume_rate("global", 1200, guaranteed=count <= 6, now=now)
        self.assertEqual(PlaytestRateWindow.objects.get(pk="global").count, 1200)
        client = Client()
        for index in range(6):
            response = client.post(ENDPOINT, json.dumps(self.body), content_type="application/json")
            self.assertEqual(response.status_code, 201 if index == 0 else 200, response.content)
        self.assertEqual(client.post(ENDPOINT, json.dumps(self.body), content_type="application/json").status_code, 429)
        self.assertEqual(PlaytestRateWindow.objects.get(pk="global").count, 1200)

    def test_upload_deadline_is_rechecked_after_waiting_for_project_lock(self):
        from .ingestion import receive_batch

        deadline = self.round.upload_deadline
        now = [deadline - timedelta(seconds=1)]
        waiting = Event()

        def mark_lock_wait(execute, sql, params, many, context):
            if "FOR SHARE" in sql and "playtests_playtestproject" in sql:
                waiting.set()
            return execute(sql, params, many, context)

        def receive():
            close_old_connections()
            try:
                with connection.execute_wrapper(mark_lock_wait):
                    receive_batch(self.body)
                return None
            except IngestionError as error:
                return error.code, error.status
            finally:
                connections.close_all()

        with patch("apps.playtests.ingestion.timezone.now", side_effect=lambda: now[0]):
            with ThreadPoolExecutor(max_workers=1) as pool:
                with transaction.atomic():
                    PlaytestProject.objects.select_for_update().get(pk=self.lab.pk)
                    future = pool.submit(receive)
                    self.assertTrue(waiting.wait(timeout=10))
                    now[0] = deadline
                result = future.result(timeout=15)
        self.assertEqual(result, ("collection_closed", 410))
        self.assertEqual(PlaytestRun.objects.count(), 0)
        self.assertEqual(PlaytestReceipt.objects.count(), 0)

    def race(self, bodies):
        barrier = Barrier(len(bodies))

        def send(body):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                response = Client().post(ENDPOINT, json.dumps(body), content_type="application/json")
                return response.status_code, response.json()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(bodies)) as workers:
            futures = [workers.submit(send, body) for body in bodies]
            return [future.result(timeout=20) for future in futures]

    def test_simultaneous_retry_has_one_receipt_and_one_event_set(self):
        result = self.race([self.body, deepcopy(self.body)])
        self.assertEqual(sorted(status for status, _ in result), [200, 201])
        self.assertEqual(result[0][1], result[1][1])
        self.assertEqual(PlaytestReceipt.objects.count(), 1)
        self.assertEqual(PlaytestEvent.objects.count(), 5)
        self.assertEqual(PlaytestTester.objects.count(), 1)

    def test_simultaneous_new_batches_with_same_events_deduplicate(self):
        other = deepcopy(self.body)
        other["batch_id"] = str(uuid.uuid4())
        result = self.race([self.body, other])
        self.assertEqual([status for status, _ in result], [201, 201])
        self.assertEqual(sorted(data["accepted_events"] for _, data in result), [0, 5])
        self.assertEqual(PlaytestEvent.objects.count(), 5)
        self.assertEqual(PlaytestBudget.objects.get().daily_events, 5)

    def test_simultaneous_conflict_cannot_overwrite_winner(self):
        other = deepcopy(self.body)
        other["events"][3]["data"]["properties"]["kind"] = "build"
        result = self.race([self.body, other])
        self.assertEqual(sorted(status for status, _ in result), [201, 409])
        winner = "scout" if result[0][0] == 201 else "build"
        self.assertEqual(PlaytestEvent.objects.get(sequence=4).payload["data"]["properties"]["kind"], winner)
        self.assertEqual(PlaytestReceipt.objects.count(), 1)

    @override_settings(PLAYTESTS_INGESTION_LIMITS={"max_project_events_per_day": 5})
    def test_simultaneous_new_runs_cannot_exceed_project_quota(self):
        other = deepcopy(self.body)
        other.update(batch_id=str(uuid.uuid4()), run_id=str(uuid.uuid4()))
        result = self.race([self.body, other])
        self.assertEqual(sorted(status for status, _ in result), [201, 429])
        self.assertEqual(PlaytestEvent.objects.count(), 5)
        self.assertEqual(PlaytestRun.objects.count(), 1)
        self.assertEqual(PlaytestBudget.objects.get().daily_events, 5)

    @override_settings(PLAYTESTS_INGESTION_LIMITS={"requests_global_per_minute": 121})
    def test_global_rate_is_atomic_across_workers(self):
        # This project has already spent its reservation; the shared overflow has one slot.
        consume_rate(f"project:{self.lab.pk}", 120)
        PlaytestRateWindow.objects.filter(pk=f"project:{self.lab.pk}").update(count=6)
        now = timezone.now()
        PlaytestRateWindow.objects.create(
            key="global", window_started_at=now, refilled_at=now, expires_at=now + timedelta(minutes=2), count=120
        )
        result = self.race([self.body, deepcopy(self.body)])
        self.assertEqual(sorted(status for status, _ in result), [201, 429])
