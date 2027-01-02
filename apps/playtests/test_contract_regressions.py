"""Regression proofs for lifecycle, input safety, replay and bounded review."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
from unittest.mock import patch
import uuid

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import DatabaseError, connection
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .adapters import ADAPTERS, Adapter, descriptor
from .contract import ROOT, InvalidJSON, compact, validate_bytes
from .errors import IngestionError
from .forms import BuildForm, DecisionForm
from .ingestion import load_batch, receive_batch
from .models import PlaytestBuild, PlaytestRateWindow, PlaytestRun, PlaytestRunState
from .policy import ingestion_policy_check, limits
from .replay import replay
from .summaries import rebuild
from .test_ingestion_incremental import STREAMS, IncrementalTestCase, chunks, load_stream, ruleset_of
from .tests import TEST_DEFINITION, LabFixture, healthy_purge, standard_batch


class AdapterLifecycleTests(LabFixture):
    def test_registry_rejects_unknown_status_at_descriptor_construction(self):
        with self.assertRaisesRegex(ValueError, "Invalid adapter status"):
            replace(descriptor("standard-1"), status="retierd")

    def test_new_builds_require_active_adapter_and_existing_builds_stay_editable(self):
        original = descriptor("standard-1")
        for status in ("active", "deprecated", "retired"):
            with self.subTest(status=status):
                existing_build = PlaytestBuild.objects.create(
                    project=self.lab,
                    label=f"existing-{status}",
                    source_revision=f"existing-{status}",
                    adapter=original.name,
                    ruleset=original.rulesets[0],
                    telemetry_definition=deepcopy(TEST_DEFINITION),
                )
                with patch.dict(ADAPTERS, {original.name: replace(original, status=status)}):
                    new_build = PlaytestBuild(
                        project=self.lab,
                        label=status,
                        source_revision=status,
                        adapter=original.name,
                        ruleset=original.rulesets[0],
                        telemetry_definition=deepcopy(TEST_DEFINITION),
                    )
                    if status == "active":
                        new_build.save()
                    else:
                        with self.assertRaises(ValidationError):
                            new_build.save()
                    existing_build.release_notes = "Historical builds remain editable."
                    existing_build.save()
                    form = BuildForm()
                    self.assertEqual(original.name in dict(form.fields["adapter"].choices), status == "active")
                    existing = BuildForm(instance=existing_build)
                    self.assertIn(original.name, dict(existing.fields["adapter"].choices))
        self.assertFalse(PlaytestBuild._meta.get_field("adapter").has_default())
        self.assertFalse(PlaytestBuild._meta.get_field("ruleset").has_default())

    @override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
    def test_receiver_accepts_active_and_deprecated_but_refuses_retired(self):
        healthy_purge()
        self.round.collection_paused = False
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.save()
        self.round.open()
        body = standard_batch(self.round)
        original = descriptor("standard-1")
        for status in ("active", "deprecated", "retired"):
            with self.subTest(status=status), patch.dict(ADAPTERS, {original.name: replace(original, status=status)}):
                response = self.client.post(
                    "/api/playtests/v1/batches/", compact(body), content_type="application/json"
                )
                self.assertEqual(response.status_code, {"active": 201, "deprecated": 200, "retired": 422}[status])
                if status == "retired":
                    self.assertEqual(response.json(), {"error": "unsupported_version"})
                    self.assertIs(descriptor(original.name).implementation, original.implementation)


class PolicyTests(SimpleTestCase):
    def test_policy_only_accepts_positive_integer_tightenings(self):
        invalid_values: tuple[object, ...] = (
            [],
            None,
            {"typo": 1},
            {"max_events_per_batch": 65},
            {"max_events_per_batch": True},
            {"max_events_per_batch": 0},
            {"max_events_per_batch": 1.5},
        )
        for invalid in invalid_values:
            with self.subTest(policy=invalid), override_settings(PLAYTESTS_INGESTION_LIMITS=invalid):
                self.assertEqual(ingestion_policy_check(None)[0].id, "playtests.E010")
                with self.assertRaises(ImproperlyConfigured):
                    limits()
        with override_settings(PLAYTESTS_INGESTION_LIMITS={"max_events_per_batch": 2, "page_size": 10}):
            self.assertEqual(ingestion_policy_check(None), [])
            self.assertEqual(limits()["max_events_per_batch"], 2)
            body = compact(standard_batch())
            with self.assertRaises(IngestionError) as raised:
                load_batch(body)
            self.assertEqual((raised.exception.code, raised.exception.status), ("schema_invalid", 422))
            validate_bytes(body)


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True, PLAYTESTS_ALLOWED_ORIGINS=["https://example.invalid"])
class UnicodeOriginTests(LabFixture):
    def setUp(self):
        self.round.collection_paused = False
        self.round.browser_origin = "https://example.invalid"
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.save()
        self.round.open()
        self.body = standard_batch(self.round)

    def post(self, body, **headers):
        return self.client.post(
            "/api/playtests/v1/batches/",
            json.dumps(body, ensure_ascii=True),
            content_type="application/json",
            **headers,
        )

    def test_lone_surrogates_anywhere_fail_before_database_admission(self):
        for comments in (True, False):
            # Exercise both policies on separate rounds, fixed before opening.
            round_ = self.build.rounds.create(
                label="Unicode policy check",
                question="Synthetic input check",
                is_test=True,
                comments_enabled=comments,
                closes_at=timezone.now() + timedelta(days=1),
                collection_paused=False,
            )
            round_.open()
            self.body.update(round_id=str(round_.pk), collection_id=str(round_.collection_id))
            for name in ("surrogate-comment", "surrogate-key", "surrogate-event", "surrogate-nested-key"):
                with self.subTest(comments=comments, fixture=name):
                    body = deepcopy(self.body)
                    if name == "surrogate-comment":
                        body["comment"] = {"comment_id": str(uuid.uuid4()), "text": "bad\ud800text"}
                    elif name == "surrogate-key":
                        body["bad\ud800key"] = "value"
                    elif name == "surrogate-event":
                        body["events"][1]["data"]["name"] = "bad\ud800name"
                    else:
                        body["events"][1]["data"]["bad\ud800key"] = "value"
                    raw = json.dumps(body, ensure_ascii=True).encode("utf-8")
                    with self.assertRaises(InvalidJSON):
                        validate_bytes(raw)
                    response = self.post(body)
                    self.assertEqual((response.status_code, response.json()), (400, {"error": "invalid_json"}))
        self.assertFalse(PlaytestRun.objects.exists())
        self.assertFalse(PlaytestRateWindow.objects.exists())

    def test_optional_browser_origin_rejects_missing_and_wrong_but_accepts_exact(self):
        self.assertFalse(self.round.require_browser_origin)
        self.assertEqual(self.post(self.body).status_code, 201)
        self.round.require_browser_origin = True
        self.round.save()
        self.assertEqual(self.post(self.body).status_code, 403)
        self.assertEqual(self.post(self.body, HTTP_ORIGIN="https://wrong.invalid").status_code, 403)
        self.assertEqual(self.post(self.body, HTTP_ORIGIN="https://example.invalid").status_code, 200)

    def test_runtime_policy_limits_apply_before_admission(self):
        for override, status in (
            ({"max_body_bytes": 20, "max_event_bytes": 20}, 413),
            ({"max_events_per_batch": 2}, 422),
            ({"max_event_bytes": 1}, 413),
            ({"max_clock_ms": 1}, 422),
            ({"max_json_depth": 1}, 400),
        ):
            with self.subTest(override=override), self.settings(PLAYTESTS_INGESTION_LIMITS=override):
                self.assertEqual(self.post(self.body).status_code, status)
        self.assertFalse(PlaytestRun.objects.exists())
        self.assertFalse(PlaytestRateWindow.objects.exists())

    def test_valid_surrogate_pair_decodes_to_supported_unicode(self):
        self.body["comment"] = {"comment_id": str(uuid.uuid4()), "text": "Great \U0001f600"}
        self.assertEqual(self.post(self.body).status_code, 201)

    def test_required_origin_cannot_be_configured_without_an_origin(self):
        self.other_round.require_browser_origin = True
        with self.assertRaises(ValidationError):
            self.other_round.save()


class ReplayRegressionTests(IncrementalTestCase):
    def test_rebuild_equals_ingestion_for_every_adapter_and_refreshes_gap_state(self):
        import random

        runs = []
        for name, (adapter, files) in STREAMS.items():
            envelope, items = load_stream(files)
            round_ = self.collection(adapter, ruleset_of(adapter, items))
            for part in chunks(random.Random(name), items):
                receive_batch(self.batch(envelope, round_, part))
            run = PlaytestRun.objects.get(round=round_)
            runs.append((run, run.summary, run.has_gaps))
            PlaytestRun.objects.filter(pk=run.pk).update(summary={}, summary_version="stale", has_gaps=not run.has_gaps)
        with patch.object(PlaytestRun, "clean", side_effect=AssertionError("rebuild must not revalidate relations")):
            result = rebuild(apply=True, force=True)
        self.assertEqual(result["failed"], [])
        self.assertEqual(result["rebuilt"], len(runs))
        for run, summary, has_gaps in runs:
            run.refresh_from_db()
            self.assertEqual((run.summary, run.has_gaps), (summary, has_gaps))
            self.assertTrue(PlaytestRunState.objects.filter(run=run).exists())

    def test_failed_run_rolls_back_and_rebuild_continues(self):
        envelope, items = load_stream(STREAMS["standard-1-resumed"][1])
        runs = []
        for _ in range(2):
            round_ = self.collection("standard-1", "standard-1")
            receive_batch(self.batch({**envelope, "run_id": str(uuid.uuid4())}, round_, items[:3]))
            runs.append(PlaytestRun.objects.get(round=round_))
        original = replay

        first = True

        def failing(adapter, events, coverage):
            nonlocal first
            if events[0][1]["event_id"] == items[0][1]["event_id"] and first:
                first = False
                raise DatabaseError("must never leak SQL")
            return original(adapter, events, coverage)

        with patch("apps.playtests.replay.replay", side_effect=failing):
            result = rebuild(apply=True, force=True)
        self.assertEqual(result["failed"], [runs[0].pk])
        self.assertEqual(result["rebuilt"], 1)
        self.assertIsNone(result["next_after"])
        self.assertFalse(result["complete"])


class StarterAdapterTests(LabFixture):
    def setUp(self):
        self.adapter = Adapter(
            "starter-1",
            "Starter",
            "apps.playtests.adapters.starter",
            ROOT / "starter/batch.schema.json",
            ROOT / "starter/manifest.json",
            ("test-rules",),
        )
        self.registration = patch.dict(ADAPTERS, {self.adapter.name: self.adapter})
        self.registration.start()
        self.addCleanup(self.registration.stop)
        self.body = json.loads((ROOT / "starter/batch.json").read_text())

    def test_starter_rejects_identity_fields_and_invalid_shared_event_structure(self):
        mutations = [
            lambda b: b.update(email="player@example.invalid"),
            lambda b: b["events"][0].update(email="player@example.invalid"),
            lambda b: b["events"][0]["data"].update(email="player@example.invalid"),
            lambda b: b["events"][0].update(event_id="not-a-uuid"),
            lambda b: b["events"][0].update(sequence=-1),
            lambda b: b["events"][0].update(clock={}),
            lambda b: b["events"][0]["clock"].update(elapsed_ms=1),
            lambda b: b["events"][0].update(phase="arbitrary"),
        ]
        for mutate in mutations:
            body = deepcopy(self.body)
            mutate(body)
            with self.subTest(body=body), self.assertRaises(ValueError):
                validate_bytes(compact(body))
        validate_bytes(compact(self.body))

    @override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
    def test_starter_ingests_and_renders_minimal_summary_with_generic_templates(self):
        healthy_purge()
        build = PlaytestBuild.objects.create(
            project=self.lab,
            label="Starter",
            source_revision="starter",
            adapter=self.adapter.name,
            ruleset="test-rules",
        )
        round_ = type(self.round).objects.create(
            build=build,
            label="Starter",
            question="Ping?",
            collection_paused=False,
            closes_at=timezone.now() + timedelta(days=1),
        )
        round_.open()
        self.body.update(collection_id=str(round_.collection_id), round_id=str(round_.pk), build_id=str(build.pk))
        response = self.client.post("/api/playtests/v1/batches/", compact(self.body), content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        run = PlaytestRun.objects.get(round=round_)
        self.assertEqual(run.summary, {"events": 1, "coverage": "from_start"})
        self.client.force_login(self.reader)
        response = self.client.get(reverse("playtests:review_round", args=[self.lab.pk, round_.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "No confirmed ending")
        self.assertNotContains(response, "Finished</span>")
        response = self.client.get(reverse("playtests:run", args=[self.lab.pk, round_.pk, run.pk]))
        self.assertContains(response, "1 events received")
        self.assertNotContains(response, "missing sequences")


class BoundedReviewTests(LabFixture):
    def test_follow_up_labels_take_one_query_per_selector(self):
        for i in range(4):
            self.build.rounds.create(label=f"Next {i}", question="Ready?")
        form = DecisionForm(round_=self.round, user=self.reviewer)
        with self.assertNumQueries(2):
            builds = str(form["follow_up_build"])
            rounds = str(form["follow_up_round"])
        self.assertIn("Build A · Game A (Studio A)", builds)
        self.assertIn("Next 3 · Build A · Game A (Studio A)", rounds)
        self.assertNotIn(str(self.round.pk), rounds)
        self.assertNotIn(str(self.other_round.pk), rounds)

    def test_evidence_widget_never_renders_run_options_and_validates_scope(self):
        from .models import PlaytestTester

        tester = PlaytestTester.objects.create(round=self.round, client_id=uuid.uuid4())
        run = PlaytestRun.objects.create(
            project=self.lab,
            round=self.round,
            tester=tester,
            client_id=uuid.uuid4(),
            coverage="partial",
            expires_at=timezone.now() + timedelta(days=1),
        )
        form = DecisionForm(round_=self.round, user=self.reviewer)
        with self.assertNumQueries(0):
            html = str(form["evidence_run"])
        self.assertIn('type="number"', html)
        self.assertNotIn("<option", html)
        form.cleaned_data = {"evidence_run": run.pk}
        self.assertEqual(form.clean_evidence_run().pk, run.pk)
        run.expires_at = timezone.now() - timedelta(seconds=1)
        run.save()
        with self.assertRaises(ValidationError):
            form.clean_evidence_run()
        form.cleaned_data = {"evidence_run": run.pk + 1000}
        with self.assertRaises(ValidationError):
            form.clean_evidence_run()

    def test_cohort_cache_and_bounded_ungrouped_scope_counts(self):
        from .test_architecture import ReviewScalingTests

        # Reuse the fixture builder without importing its TestCase into discovery twice.
        ReviewScalingTests.setUp(self)
        self.client.force_login(self.reviewer)
        cache.clear()
        url = reverse("playtests:review_round", args=[self.lab.pk, self.round.pk])
        with CaptureQueriesContext(connection) as queries:
            first = self.client.get(url)
        self.assertEqual(first.status_code, 200)
        counts = [q["sql"] for q in queries if "COUNT(" in q["sql"] and "playtests_playtestrun" in q["sql"]]
        # One listing count and one current-summary coverage count for the full capped scope.
        self.assertEqual(len(counts), 2)
        self.assertTrue(all("GROUP BY" not in sql for sql in counts))
        with patch("apps.playtests.review.cohort", side_effect=AssertionError("cohort should be cached")):
            second = self.client.get(url, {"page": 2}, HTTP_HX_REQUEST="true", HTTP_HX_TARGET="lab-round-content")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.context["summary"], first.context["summary"])
