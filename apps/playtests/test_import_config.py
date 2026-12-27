"""Awakening upgrade path: a gtc-web dumpdata export keeps the IDs baked into shipped builds."""

from dataclasses import replace
from datetime import datetime
from datetime import timezone as datetime_timezone
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import uuid

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from apps.registry.models import Project, Studio

from .adapters import ADAPTERS
from .contract import LIMITS, ROOT, compact
from .models import (
    PlaytestBudget,
    PlaytestBuild,
    PlaytestComment,
    PlaytestEvent,
    PlaytestProject,
    PlaytestReceipt,
    PlaytestRound,
    PlaytestRun,
    PlaytestRunState,
)
from .replay import canonical, digest, event_hash, normalized, replay, stored_items
from .retention import charges
from .tests import healthy_purge

EXPORT = Path(__file__).resolve().parent / "testdata/gtc_web_export.json"
FIXTURES = Path(__file__).resolve().parents[2] / "contracts/playtests/awakening-6/fixtures"
ANCHOR = datetime(2026, 12, 9, 15, 0, tzinfo=datetime_timezone.utc)
ORIGIN = "https://html-classic.itch.zone"
ENDPOINT = "/api/playtests/v1/batches/"


def uid(number):
    return f"a0000000-0000-4000-8000-{number:012x}"


LAB, BUILD, ROUND, COLLECTION = uid(1), uid(4), uid(7), uid(10)
TESTER, RUN, SESSION = uid(0x22), uid(0x32), uid(0x42)
BATCHES, COMMENT = (uid(0x52), uid(0x53)), uid(0x61)


def live_body(number, **ids):
    """A batch of the 0.9.6 build exactly as the client would send it to the new base URL."""
    body = json.loads((FIXTURES / f"batch-alignment7-normal-{number:02d}.json").read_text())
    body.update(collection_id=COLLECTION, build_id=BUILD, round_id=ROUND, tester_id=TESTER, run_id=RUN)
    body.update(session_id=SESSION, batch_id=BATCHES[number - 1] if number <= 2 else str(uuid.uuid4()))
    if number == 2:
        body["comment"] = {"comment_id": COMMENT, "text": "Loved it, write me at player@example.invalid"}
    body.update(ids)
    return body


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True, PLAYTESTS_ALLOWED_ORIGINS=[ORIGIN])
class ImportPlaytestConfigTests(TestCase):
    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=ANCHOR)
        clock.start()
        self.addCleanup(clock.stop)
        healthy_purge()

    def run_import(self, *args, path=EXPORT):
        output = StringIO()
        call_command("import_playtest_config", str(path), *args, stdout=output)
        return json.loads(output.getvalue())

    def edited_export(self, change):
        records = json.loads(EXPORT.read_text())
        change(records)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "export.json"
        path.write_text(json.dumps(records))
        return path

    def post(self, body):
        return self.client.post(ENDPOINT, compact(body), content_type="application/json", HTTP_ORIGIN=ORIGIN)

    def counts(self):
        return [
            model.objects.count()
            for model in (Studio, Project, PlaytestProject, PlaytestBuild, PlaytestRound, PlaytestRun, PlaytestEvent)
        ]

    def test_nul_comment_and_event_are_rejected_by_shared_import_contract(self):
        for model_name, field_name in (("playtests.playtestcomment", "text"), ("playtests.playtestevent", "payload")):

            def corrupt(records):
                row = next(
                    record
                    for record in records
                    if record["model"] == model_name
                    and (
                        model_name == "playtests.playtestcomment"
                        or record["fields"]["run"]
                        == next(r["fields"]["run"] for r in records if r["model"] == "playtests.playtestcomment")
                    )
                )
                if field_name == "text":
                    row["fields"]["text"] = "hello\0world"
                else:
                    row["fields"]["payload"]["data"]["seed"] = "hello\0world"

            path = self.edited_export(corrupt)
            with self.subTest(model=model_name), self.assertRaisesMessage(CommandError, "invalid_json"):
                self.run_import("--include-runs", "--apply", path=path)
            self.assertEqual(self.counts(), [0] * 7)

    def test_dry_run_reports_the_plan_and_writes_nothing(self):
        report = self.run_import()
        self.assertEqual(report["mode"], "dry_run")
        self.assertEqual(
            report["created"],
            {
                "playtests.playtestbuild": 3,
                "playtests.playtestproject": 1,
                "playtests.playtestround": 3,
                "registry.project": 1,
                "registry.studio": 1,
            },
        )
        self.assertEqual(report["ignored"]["playtests.playtestmembership"], 1)
        self.assertEqual(report["ignored"]["playtests.playtestdecision"], 1)
        self.assertEqual(report["ignored"]["playtests.playtestevent"], 69)
        self.assertEqual(self.counts(), [0] * 7)

    def test_apply_keeps_baked_ids_and_a_live_batch_is_accepted(self):
        report = self.run_import("--apply")
        self.assertIn("note", report)
        round_ = PlaytestRound.objects.select_related("build__project__project__studio").get(pk=ROUND)
        self.assertEqual(str(round_.collection_id), COLLECTION)
        self.assertEqual(str(round_.build_id), BUILD)
        self.assertEqual(str(round_.build.project_id), LAB)
        self.assertEqual((round_.build.adapter, round_.build.ruleset), ("awakening-6", "alignment-7"))
        self.assertEqual(round_.browser_origin, ORIGIN)
        self.assertEqual(round_.build.project.project.studio.slug, "example-studio")
        self.assertFalse(Studio.objects.filter(slug="unrelated").exists())
        self.assertEqual(PlaytestRound.objects.filter(collection_paused=False).count(), 0)
        body = live_body(1, run_id=str(uuid.uuid4()), batch_id=str(uuid.uuid4()))
        # Imported rounds stay paused: the client keeps its queue and retries (503).
        response = self.post(body)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"], "collection_paused")
        PlaytestRound.objects.filter(pk=ROUND).update(collection_paused=False)
        response = self.post(body)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["accepted_events"], 32)
        self.assertEqual(response["Access-Control-Allow-Origin"], ORIGIN)
        self.assertTrue(response.json()["run_expires_at"].endswith("Z"))

    def test_awakening_8_import_preserves_build_rulesets_and_accepts_new_runs(self):
        rulesets = {uid(2): "alignment-11", uid(3): "alignment-12", BUILD: "alignment-13"}

        def use_v8(records):
            for record in records:
                if record["model"] == "playtests.playtestbuild":
                    record["fields"].update(adapter="awakening-8", ruleset=rulesets[record["pk"]])

        path = self.edited_export(use_v8)
        self.run_import("--apply", path=path)
        builds = PlaytestBuild.objects.filter(adapter="awakening-8")
        self.assertEqual({str(build.pk): build.ruleset for build in builds}, rulesets)
        self.assertFalse(PlaytestRound.objects.filter(collection_paused=False).exists())

        body = json.loads((ROOT / "awakening-8/fixtures/page.json").read_text())
        body.update(collection_id=COLLECTION, build_id=BUILD, round_id=ROUND, coverage="from_start")
        body["events"] = body["events"][:2]
        start, session = body["events"]
        start.update(type="run_started", phase="placing", game_month=0)
        start["data"]["ruleset"] = rulesets[BUILD]
        session.update(phase="placing", game_month=0, data={"mode": "new"})
        PlaytestRound.objects.filter(pk=ROUND).update(collection_paused=False)
        response = self.post(body)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["accepted_events"], 2)

    def test_retired_adapter_runs_can_be_imported_for_historical_review(self):
        retired = replace(ADAPTERS["awakening-6"], status="retired")
        with patch.dict(ADAPTERS, {"awakening-6": retired}):
            self.run_import("--apply", "--include-runs")
            self.assertTrue(PlaytestEvent.objects.exists())
            self.assertTrue(PlaytestRun.objects.get().summary)
            self.assertEqual(self.post(live_body(1)).status_code, 422)

    def test_reimport_is_a_no_op_even_after_local_operational_changes(self):
        self.run_import("--apply", "--include-runs")
        before = self.counts()
        budget = PlaytestBudget.objects.values().get()
        PlaytestRound.objects.filter(pk=ROUND).update(collection_paused=False)
        report = self.run_import("--apply", "--include-runs")
        self.assertEqual(report["created"], {})
        self.assertEqual(report["unchanged"]["playtests.playtestround"], 3)
        self.assertEqual(report["unchanged"]["playtests.playtestrun"], 1)
        self.assertEqual(self.counts(), before)
        self.assertEqual(PlaytestBudget.objects.values().get(), budget)
        self.assertFalse(PlaytestRound.objects.get(pk=ROUND).collection_paused)

    def test_mismatching_data_is_rejected_and_nothing_is_written(self):
        def field(model, pk, name, value):
            def change(records):
                for record in records:
                    if record["model"] == model and record["pk"] == pk:
                        record["fields"][name] = value

            return change

        for change, message in (
            (field("playtests.playtestbuild", BUILD, "adapter", "awakening-99"), "unknown adapter"),
            (field("playtests.playtestbuild", BUILD, "ruleset", "alignment-1"), "not registered"),
            (field("playtests.playtesttester", 2, "round", uid(6)), "missing round or tester"),
        ):
            with self.subTest(message=message), self.assertRaisesMessage(CommandError, message):
                self.run_import("--apply", "--include-runs", path=self.edited_export(change))
            self.assertEqual(self.counts(), [0] * 7)
        self.run_import("--apply")
        before = self.counts()
        for change, message in (
            (field("playtests.playtestround", ROUND, "collection_id", str(uuid.uuid4())), "collection_id"),
            (field("playtests.playtestbuild", BUILD, "source_revision", "other"), "source_revision"),
            (field("alumni.studio", 7, "name", "Renamed"), "registry.studio"),
        ):
            with self.subTest(message=message), self.assertRaisesMessage(CommandError, message):
                self.run_import("--apply", path=self.edited_export(change))
            self.assertEqual(self.counts(), before)
        self.assertEqual(str(PlaytestRound.objects.get(pk=ROUND).collection_id), COLLECTION)

    def test_tampered_event_is_rejected(self):
        def change(records):
            event = next(r for r in records if r["model"] == "playtests.playtestevent" and r["pk"] == 2005)
            event["fields"]["payload"]["game_month"] += 1

        with self.assertRaisesMessage(CommandError, "content hash"):
            self.run_import("--apply", "--include-runs", path=self.edited_export(change))
        self.assertEqual(self.counts(), [0] * 7)

    def rehashed(self, pk, mutate):
        """Change one event payload and recompute its hash and size as a consistent export would."""

        def change(records):
            sessions = {r["pk"]: r["fields"]["client_id"] for r in records if r["model"] == "playtests.playtestsession"}
            event = next(r for r in records if r["model"] == "playtests.playtestevent" and r["pk"] == pk)
            mutate(event["fields"]["payload"])
            payload = event["fields"]["payload"]
            event["fields"]["content_hash"] = event_hash(sessions[event["fields"]["session"]], payload)
            event["fields"]["size_bytes"] = len(canonical(payload))

        return change

    def all_counts(self):
        models = (PlaytestComment, PlaytestReceipt, PlaytestRunState, PlaytestBudget)
        return [*self.counts(), *(model.objects.count() for model in models)]

    def test_correctly_hashed_events_outside_the_contract_roll_back_the_whole_import(self):
        cases = (
            ("identity field", lambda payload: payload.update(email="player@example.invalid")),
            ("identity field in data", lambda payload: payload["data"].update(name="Player One")),
            ("invalid value", lambda payload: payload.update(game_month=-1)),
            (
                "unbalanced clock",
                lambda payload: payload["clock"].update(elapsed_ms=payload["clock"]["elapsed_ms"] + 1),
            ),
        )
        for label, mutate in cases:
            with self.subTest(label), self.assertRaisesMessage(CommandError, "fails the awakening-6 contract"):
                self.run_import("--apply", "--include-runs", path=self.edited_export(self.rehashed(2005, mutate)))
            # Configuration was written first in the same transaction: nothing remains.
            self.assertEqual(self.all_counts(), [0] * 11)

    def test_comment_outside_the_contract_is_rejected(self):
        def change(records):
            comment = next(r for r in records if r["model"] == "playtests.playtestcomment")
            comment["fields"]["text"] = "x" * (LIMITS["max_comment_characters"] + 1)

        with self.assertRaisesMessage(CommandError, "playtests.playtestcomment 1 fails the awakening-6 contract"):
            self.run_import("--apply", "--include-runs", path=self.edited_export(change))
        self.assertEqual(self.all_counts(), [0] * 11)

    def test_imported_events_are_stored_exactly_as_ingestion_stores_them(self):
        self.run_import("--apply", "--include-runs")
        run = PlaytestRun.objects.get()
        for event in run.events.select_related("session"):
            self.assertEqual(event.content_hash, event_hash(event.session.client_id, event.payload))
            self.assertEqual(event.size_bytes, len(canonical(event.payload)))
            self.assertEqual(event.payload, normalized(event.payload))
        self.assertEqual(
            PlaytestComment.objects.get().content_hash,
            digest({"comment_id": COMMENT, "text": live_body(2)["comment"]["text"]}),
        )

    def test_include_runs_carries_unexpired_runs_and_clients_continue_them(self):
        report = self.run_import("--apply", "--include-runs")
        self.assertEqual(report["skipped"], {"playtests.playtestrun (expired)": 1})
        run = PlaytestRun.objects.get()
        self.assertEqual(str(run.client_id), RUN)
        self.assertEqual(run.expires_at, datetime(2027, 6, 9, 14, 40, tzinfo=datetime_timezone.utc))
        self.assertEqual((run.events.count(), run.receipts.count()), (64, 2))
        comment = PlaytestComment.objects.get()
        self.assertTrue(comment.redacted)
        self.assertNotIn("example.invalid", comment.text)
        has_gaps, summary, _ = replay("awakening-6", stored_items(run, LIMITS["max_sequence"]), run.coverage)
        self.assertEqual((run.summary, run.has_gaps), (json.loads(json.dumps(summary)), has_gaps))
        budget = PlaytestBudget.objects.get()
        expected = charges(PlaytestRun.objects.all())
        self.assertEqual((budget.retained_events, budget.retained_bytes), (64, expected["bytes"]))
        self.assertEqual(budget.daily_events, 0)
        PlaytestRound.objects.filter(pk=ROUND).update(collection_paused=False)
        # A queued batch already receipted on gtc-web gets its original receipt back.
        for number, receipt in ((1, uid(0x72)), (2, uid(0x73))):
            response = self.post(live_body(number))
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()["receipt_id"], receipt)
        response = self.post(live_body(3))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["accepted_events"], 32)
        run.refresh_from_db()
        has_gaps, summary, _ = replay("awakening-6", stored_items(run, LIMITS["max_sequence"]), run.coverage)
        self.assertEqual((run.summary, run.has_gaps), (json.loads(json.dumps(summary)), has_gaps))
        self.assertEqual(PlaytestRunState.objects.get(run=run).event_count, 96)
        self.assertEqual(PlaytestReceipt.objects.count(), 3)
