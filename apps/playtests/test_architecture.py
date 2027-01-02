"""Boundary proofs: new adapters, private responses, admission and bounded review."""

import ast
from copy import deepcopy
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
from typing import Any
from unittest.mock import patch
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection
from django.template.loader import get_template
from django.test import Client, SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from jsonschema import Draft202012Validator

from .adapters import ADAPTERS, Adapter, configure_registries, descriptor
from .contract import ENVELOPE, ROOT, compact, validate_bytes, validator_for
from .errors import ContractViolation
from .models import PlaytestBuild, PlaytestComment, PlaytestRateWindow, PlaytestRun, PlaytestTester
from .tests import LabFixture, standard_batch


class AdapterResourceTests(SimpleTestCase):
    def test_every_registered_adapter_has_executable_contract_and_presentation(self):
        catalog = json.loads((ROOT / "registry.json").read_text())
        self.assertTrue(set(catalog["adapters"]) <= set(ADAPTERS))
        for name, adapter in ADAPTERS.items():
            with self.subTest(adapter=name):
                self.assertTrue(adapter.rulesets)
                self.assertIn(adapter.status, ("active", "deprecated", "retired"))
                self.assertTrue(adapter.summary_version)
                validator_for(adapter.schema_path)
                manifest = json.loads(adapter.fixtures_path.read_text())
                self.assertTrue(manifest["valid_batches"] or manifest.get("valid_streams"))
                for filename in manifest["valid_batches"]:
                    validate_bytes((adapter.fixtures_path.parent / filename).read_bytes(), allow_retired=True)
                for template in (
                    adapter.cohort_template,
                    adapter.run_template,
                    adapter.timeline_template,
                    adapter.row_template,
                    adapter.run_heading_template,
                ):
                    get_template(template)
        self.assertEqual(catalog.get("legacy_default", ""), "")

    def test_starter_adapter_uses_public_api_and_core_holds_no_reference_games(self):
        starter = ROOT.parents[1] / "apps/playtests/adapters/starter.py"
        for node in ast.walk(ast.parse(starter.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module and "playtests" in node.module:
                self.assertEqual(node.module, "apps.playtests.adapter_api", str(starter))
        self.assertFalse((ROOT.parents[1] / "adapters_builtin").exists())
        self.assertFalse(list((ROOT.parents[1] / "apps/playtests/adapters").glob("awakening*.py")))
        self.assertFalse((ROOT.parents[1] / "templates/playtests/adapters/awakening").exists())

    def test_shared_abandonment_reason_bounds_external_adapters(self):
        validator = Draft202012Validator(ENVELOPE["$defs"]["run_abandoned"])
        self.assertTrue(validator.is_valid({"type": "run_abandoned", "data": {"reason": "x" * 64}}))
        self.assertFalse(validator.is_valid({"type": "run_abandoned", "data": {"reason": "x" * 65}}))

    def test_pinned_htmx_matches_recorded_checksum(self):
        asset = settings.BASE_DIR / "static/js/htmx.min.js"
        checksum = hashlib.sha256(asset.read_bytes()).hexdigest()
        self.assertIn(checksum, (asset.parent / "README.md").read_text())
        self.assertIn("2.0.4", asset.read_text())

    def test_domain_conflicts_have_no_http_status(self):
        error = ContractViolation("content_conflict", "conflict")
        self.assertEqual(error.kind, "conflict")
        self.assertFalse(hasattr(error, "status"))


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class AdmissionPrivacyTests(LabFixture):
    def setUp(self):
        self.round.closes_at = timezone.now() + timedelta(days=2)
        self.round.collection_paused = False
        self.round.save()
        self.round.open()
        self.body = standard_batch(self.round)

    def post(self, body):
        return self.client.post("/api/playtests/v1/batches/", compact(body), content_type="application/json")

    def test_malformed_discriminators_are_stable_4xx_before_rate_admission(self):
        values: tuple[object, ...] = ({}, [], None, 3, True, "standard-1\n", "")
        for value in values:
            with self.subTest(adapter=value):
                body = {**self.body, "adapter": value}
                response = self.post(body)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.content, b'{"error": "unsupported_version"}')
        for field in ("collection_id", "round_id", "build_id", "tester_id", "run_id", "session_id", "batch_id"):
            with self.subTest(uuid=field):
                body = {**self.body, field: self.body[field] + "\n"}
                response = self.post(body)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.content, b'{"error": "schema_invalid"}')
        for nested in ("event_id", "comment_id"):
            body = deepcopy(self.body)
            if nested == "event_id":
                body["events"][0][nested] += "\n"
            else:
                body["comment"] = {"comment_id": str(uuid.uuid4()) + "\n", "text": "feedback"}
            response = self.post(body)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.content, b'{"error": "schema_invalid"}')
        self.assertFalse(PlaytestRateWindow.objects.exists())
        self.assertFalse(PlaytestRun.objects.exists())

    def test_unknown_collection_does_not_consume_global_circuit_breaker(self):
        body = {**self.body, "collection_id": str(uuid.uuid4())}
        self.assertEqual(self.post(body).status_code, 404)
        self.assertFalse(PlaytestRateWindow.objects.exists())
        self.assertEqual(self.post(self.body).status_code, 201)
        self.assertEqual(PlaytestRateWindow.objects.get(pk="global").count, 1)

    def test_missing_adapter_is_rejected_by_default_and_honors_external_legacy_default(self):
        missing = deepcopy(self.body)
        missing.pop("adapter")
        response = self.post(missing)
        self.assertEqual((response.status_code, response.json()), (422, {"error": "unsupported_version"}))

        with TemporaryDirectory() as folder:
            root = Path(folder)
            registry_path = root / "legacy.registry.json"
            registry_path.write_text(
                json.dumps(
                    {
                        "envelope_version": "1.0",
                        "legacy_default": "starter-1",
                        "adapters": {
                            "starter-1": {
                                "label": "Starter 1",
                                "api_version": 1,
                                "module": "apps.playtests.adapters.starter",
                                "schema": str(ROOT / "starter/batch.schema.json"),
                                "fixtures": str(ROOT / "starter/manifest.json"),
                                "rulesets": ["starter-1"],
                                "status": "active",
                            }
                        },
                    }
                )
            )
            self.addCleanup(lambda: configure_registries([]))
            configure_registries([str(registry_path)])
            legacy_build = PlaytestBuild.objects.create(
                project=self.lab,
                label="Legacy",
                source_revision="legacy",
                adapter="starter-1",
                ruleset="starter-1",
            )
            legacy_round = self.round.__class__.objects.create(
                build=legacy_build,
                label="Legacy",
                question="Legacy default?",
                collection_paused=False,
                closes_at=timezone.now() + timedelta(days=1),
            )
            legacy_round.open()
            body = json.loads((ROOT / "starter/batch.json").read_text())
            body.pop("adapter")
            body.update(
                collection_id=str(legacy_round.collection_id),
                round_id=str(legacy_round.pk),
                build_id=str(legacy_build.pk),
            )
            self.assertEqual(self.post(body).status_code, 201)

    def test_comment_redaction_is_durable_and_idempotent(self):
        comment_id = str(uuid.uuid4())
        self.body["comment"] = {
            "comment_id": comment_id,
            "text": "Mail me at player@example.invalid, +593 99 123 4567 https://example.invalid/x www.example.invalid "
            + str(uuid.uuid4()),
        }
        first = self.post(self.body)
        self.assertEqual(first.status_code, 201)
        stored = PlaytestComment.objects.get()
        self.assertTrue(stored.redacted)
        self.assertEqual(stored.text.count("[redacted]"), 5)
        self.assertNotIn("example.invalid", stored.text)
        self.assertNotIn("593", stored.text)
        self.assertEqual(self.post(self.body).json(), first.json())
        # Another batch referencing the same comment is deduplicated after redaction.
        self.body["batch_id"] = str(uuid.uuid4())
        self.assertFalse(self.post(self.body).json()["accepted_comment"])
        self.body["batch_id"] = str(uuid.uuid4())
        self.body["comment"]["text"] = self.body["comment"]["text"].replace("player@", "different@")
        self.assertEqual(self.post(self.body).status_code, 409)
        self.assertEqual(PlaytestComment.objects.count(), 1)

    def test_comment_hash_deduplicates_after_redaction_rules_change(self):
        self.body["comment"] = {"comment_id": str(uuid.uuid4()), "text": "feedback"}
        self.assertEqual(self.post(self.body).status_code, 201)
        self.body["batch_id"] = str(uuid.uuid4())
        with patch("apps.playtests.ingestion.redact", return_value=("changed stored representation", True)):
            self.assertEqual(self.post(self.body).status_code, 201)
        self.assertEqual(PlaytestComment.objects.get().text, "feedback")
        self.body["batch_id"] = str(uuid.uuid4())
        self.body["comment"]["text"] = "different feedback"
        self.assertEqual(self.post(self.body).status_code, 409)
        PlaytestComment.objects.update(content_hash="")
        self.body["batch_id"] = str(uuid.uuid4())
        self.assertEqual(self.post(self.body).status_code, 409)

    def test_redaction_expansion_respects_the_storage_character_limit(self):
        self.body["comment"] = {"comment_id": str(uuid.uuid4()), "text": "a@b.co " * 140}
        self.assertEqual(self.post(self.body).status_code, 201)
        comment = PlaytestComment.objects.get()
        self.assertTrue(comment.redacted)
        self.assertLessEqual(len(comment.text), 1000)
        self.assertNotIn("a@b.co", comment.text)

    def test_disabled_comments_acknowledge_events_without_legacy_retry(self):
        # Comment policy is chosen before opening; an opened round is immutable.
        self.round = self.build.rounds.create(
            label="No comments",
            question="Synthetic privacy check",
            is_test=True,
            comments_enabled=False,
            closes_at=timezone.now() + timedelta(days=1),
            collection_paused=False,
        )
        self.round.open()
        self.body.update(round_id=str(self.round.pk), collection_id=str(self.round.collection_id))
        self.body["comment"] = {"comment_id": str(uuid.uuid4()), "text": "feedback"}
        first = self.post(self.body)
        self.assertEqual(first.status_code, 201)
        self.assertFalse(first.json()["accepted_comment"])
        self.assertEqual(self.post(self.body).status_code, 200)
        self.assertFalse(PlaytestComment.objects.exists())

    def test_unredacted_comment_is_flagged_false(self):
        self.body["comment"] = {"comment_id": str(uuid.uuid4()), "text": "The tutorial explains the power clearly."}
        self.assertEqual(self.post(self.body).status_code, 201)
        self.assertFalse(PlaytestComment.objects.get().redacted)

    def test_private_json_and_html_share_headers_even_for_redirects_errors_and_methods(self):
        paths = [
            reverse("playtests:project", args=[self.lab.pk]),
            reverse("playtests:round", args=[self.lab.pk, self.round.pk]),
            reverse("playtests:review_round", args=[self.lab.pk, self.round.pk]),
        ]
        for path in paths:
            with self.subTest(path=path):
                self.client.logout()
                response = self.client.get(path, {"tester": str(uuid.uuid4())})
                self.assertEqual(response.status_code, 302)
                self.assertNotIn(str(self.lab.pk), response["Location"])
                self.assertNotIn(str(self.round.pk), response["Location"])
                self.assertNotIn("tester", response["Location"])
                self.assertEqual(response["Cache-Control"], "private, no-store")
                self.assertEqual(response["Referrer-Policy"], "no-referrer")
                self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")
                self.assertIn("Cookie", response["Vary"])
                self.client.force_login(self.stranger)
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response["Cache-Control"], "private, no-store")
                self.client.force_login(self.reader)
                response = self.client.delete(path)
                self.assertEqual(response.status_code, 405)
                self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")

    def test_run_cannot_reference_a_foreign_project_or_tester_round(self):
        self.assertEqual(self.post(self.body).status_code, 201)
        run = PlaytestRun.objects.get()
        run.project = self.other_lab
        with self.assertRaises(ValidationError):
            run.save()
        run.project = self.lab
        run.tester = PlaytestTester.objects.create(round=self.other_round, client_id=uuid.uuid4())
        with self.assertRaises(ValidationError):
            run.save()


class SyntheticSummary:
    def __init__(self, coverage):
        self.coverage = coverage
        self.count = 0

    def add(self, session_id, event):
        self.count += 1

    def result(self):
        return {"events": self.count, "outcome": "observed", "coverage": self.coverage, "complete": False}


def synthetic_cohort(reports):
    return {"runs": len(reports), "testers": len({report["tester_id"] for report in reports})}


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class SyntheticAdapterTests(LabFixture):
    def test_third_game_ingests_and_renders_with_registration_only(self):
        module = ModuleType("synthetic_adapter_defined_in_this_test_only")
        for name, implementation in {
            "SUMMARY_VERSION": "synthetic-1:1",
            "validate_batch": lambda batch: None,
            "validate_stream": lambda items, coverage: False,
            "RunSummary": SyntheticSummary,
            "summarize_cohort": synthetic_cohort,
        }.items():
            setattr(module, name, implementation)
        with TemporaryDirectory() as temporary_directory:
            folder = Path(temporary_directory)
            schema = {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "$id": "urn:playtest-lab:synthetic-1",
                "allOf": [{"$ref": "urn:playtest-lab:envelope:1.0"}],
                "properties": {
                    "adapter": {"const": "synthetic-1"},
                    "events": {
                        "items": {
                            "type": "object",
                            "required": ["event_id", "sequence", "type", "phase", "clock", "data"],
                            "properties": {"type": {"const": "ping"}},
                        }
                    },
                },
                "unevaluatedProperties": False,
            }
            schema_path = folder / "batch.schema.json"
            schema_path.write_text(json.dumps(schema))
            (folder / "manifest.json").write_text('{"valid_batches": ["batch.json"]}')
            (folder / "synthetic.html").write_text("<p>Synthetic game: {{ report.events }}{{ summary.runs }}</p>")
            adapter = Adapter(
                "synthetic-1",
                "Synthetic game",
                module,
                schema_path,
                folder / "manifest.json",
                ("test-rules",),
                cohort_template="synthetic.html",
                run_template="synthetic.html",
            )
            templates = deepcopy(settings.TEMPLATES)
            templates[0]["DIRS"] = [folder, *templates[0].get("DIRS", [])]
            with patch.dict(ADAPTERS, {"synthetic-1": adapter}), override_settings(TEMPLATES=templates):
                build = PlaytestBuild.objects.create(
                    project=self.lab,
                    label="Third game",
                    source_revision="test",
                    adapter="synthetic-1",
                    ruleset="test-rules",
                )
                round_ = self.round.__class__.objects.create(
                    build=build,
                    label="Synthetic",
                    question="A new game?",
                    collection_paused=False,
                    closes_at=timezone.now() + timedelta(days=1),
                )
                round_.open()
                body: dict[str, Any] = {
                    key: str(uuid.uuid4()) for key in ("tester_id", "run_id", "session_id", "batch_id")
                }
                body.update(
                    adapter="synthetic-1",
                    schema_version="1.0",
                    collection_id=str(round_.collection_id),
                    build_id=str(build.pk),
                    round_id=str(round_.pk),
                    participation_version="playtests-v1",
                    coverage="from_start",
                    events=[
                        {
                            "event_id": str(uuid.uuid4()),
                            "sequence": 1,
                            "type": "ping",
                            "phase": "test",
                            "data": {},
                            "clock": {
                                key: 0
                                for key in (
                                    "elapsed_ms",
                                    "simulation_ms",
                                    "planning_ms",
                                    "background_ms",
                                    "excluded_ms",
                                )
                            },
                        }
                    ],
                )
                (folder / "batch.json").write_bytes(compact(body))
                self.assertIsNone(PlaytestBuild._meta.get_field("adapter").choices)
                self.assertIsNone(PlaytestBuild._meta.get_field("ruleset").choices)
                self.assertEqual(validate_bytes(compact(body)), body)
                response = self.client.post(
                    "/api/playtests/v1/batches/", compact(body), content_type="application/json"
                )
                self.assertEqual(response.status_code, 201, response.content)
                run = PlaytestRun.objects.get(round=round_)
                self.assertEqual(
                    run.summary, {"events": 1, "outcome": "observed", "coverage": "from_start", "complete": False}
                )
                self.client.force_login(self.reader)
                for route, args in [
                    ("review_round", [self.lab.pk, round_.pk]),
                    ("run", [self.lab.pk, round_.pk, run.pk]),
                ]:
                    response = self.client.get(reverse("playtests:" + route, args=args))
                    self.assertContains(response, "Synthetic game: 1")
                    self.assertNotContains(response, "Difficulty")
                    self.assertNotContains(response, "Starting region")
                self.assertContains(response, "/static/js/htmx.min.js")
                self.assertContains(response, "ping")


class ReviewScalingTests(LabFixture):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        from .reporting import summarize_for

        self.tester = PlaytestTester.objects.create(round=self.round, client_id=uuid.uuid4())
        summary = summarize_for("standard-1", (), "partial")
        PlaytestRun.objects.bulk_create(
            [
                PlaytestRun(
                    project=self.lab,
                    round=self.round,
                    tester=self.tester,
                    client_id=uuid.uuid4(),
                    coverage="partial",
                    expires_at=timezone.now() + timedelta(days=1),
                    summary=summary,
                    summary_version=descriptor("standard-1").summary_version,
                )
                for _ in range(1005)
            ]
        )
        self.client.force_login(self.reader)

    def test_sql_pagination_and_explicit_bounded_aggregation(self):
        from .summaries import observed_summary

        with (
            CaptureQueriesContext(connection) as queries,
            patch("apps.playtests.cohorts.observed_summary", wraps=observed_summary) as summarize,
        ):
            response = self.client.get(
                reverse("playtests:review_round", args=[self.lab.pk, self.round.pk]), {"page": 2}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["runs"]), 50)
        self.assertEqual(response.context["runs"].paginator.count, 1005)
        self.assertTrue(response.context["summary"]["truncated"])
        self.assertEqual(response.context["summary"]["runs"], 1000)
        self.assertEqual(summarize.call_count, 1000 + 50)
        sql = [query["sql"].lower() for query in queries]
        reports = [query for query in sql if "playtests_playtestrun" in query and "limit " in query]
        self.assertTrue(any("limit 50 offset 50" in query for query in reports))
        self.assertTrue(any("limit 1000" in query for query in reports))
        self.assertFalse(any("telemetry_definition" in query for query in reports))
        self.assertFalse(any("playtests_playtestevent" in query for query in sql))

    def test_stale_summaries_are_explicit_without_event_replay_on_get(self):
        PlaytestRun.objects.update(summary_version="stale")
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("playtests:review_round", args=[self.lab.pk, self.round.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["summary"]["summary_unavailable"], 1005)
        self.assertEqual(response.context["summary"]["observed_runs"], 0)
        self.assertContains(response, "need their summary rebuilt")
        self.assertTrue(all(report["summary_unavailable"] for report in response.context["runs"]))
        self.assertFalse(any("playtests_playtestevent" in query["sql"].lower() for query in queries))

    def test_streamed_export_includes_all_runs_beyond_aggregation_bound(self):
        client = Client()
        client.force_login(self.reader)
        response = client.get(reverse("playtests:round_export", args=[self.lab.pk, self.round.pk]))
        self.assertTrue(response.streaming)
        parts = list(response.streaming_content)
        self.assertGreater(len(parts), 1000)
        data = json.loads(b"".join(parts))
        self.assertEqual(len(data["runs"]), 1005)
        self.assertEqual(data["summary"]["runs"], 1000)
        self.assertEqual(data["summary"]["total_runs"], 1005)
        self.assertTrue(data["summary"]["truncated"])


class ContractDocumentationTests(SimpleTestCase):
    def test_documented_self_test_json_matches_offline_validator_output(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "validate.py"), "--self-test"],
            cwd=ROOT.parents[1],
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        actual = result.stdout.strip()
        self.assertIs(json.loads(actual)["valid"], True)
        for name in ("CONTRIBUTING.md",):
            with self.subTest(document=name):
                blocks = re.findall(r"```json\n(.*?)\n```", (ROOT.parents[1] / name).read_text(), re.DOTALL)
                examples = [block.strip() for block in blocks if '"input": "self-test"' in block]
                self.assertEqual(examples, [actual])
