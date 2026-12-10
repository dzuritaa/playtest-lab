from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import uuid

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .contract import validate_bytes
from .models import PlaytestBuild, PlaytestEvent, PlaytestRun
from .tests import LabFixture

FIXTURE = Path(__file__).resolve().parents[2] / "contracts/playtests/laneheroes-1/fixtures/two-battles.json"


def batches():
    return json.loads(FIXTURE.read_text())


class LaneContractTests(SimpleTestCase):
    def test_both_adapters_validate_without_synthetic_months(self):
        for batch in batches():
            self.assertEqual(validate_bytes(json.dumps(batch).encode())["adapter"], "laneheroes-1")
            self.assertNotIn("game_month", batch["events"][0])

    def test_closed_payload_and_effect_validation(self):
        body = batches()[0]
        for mutate in (
            lambda p: p.update(adapter="unknown-1"),
            lambda p: p["events"][0]["data"].update(email="person@example.invalid"),
            lambda p: p["events"][0].update(game_month=0),
            lambda p: p["events"][0]["clock"].update(simulation_ms=-1),
        ):
            changed = deepcopy(body)
            mutate(changed)
            with self.assertRaises(ValueError):
                validate_bytes(json.dumps(changed).encode())


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class LaneReceiverTests(LabFixture):
    def setUp(self):
        self.lane_build = PlaytestBuild.objects.create(
            project=self.lab,
            label="Lane v1",
            source_revision="lane-test",
            adapter="laneheroes-1",
            ruleset="prototype-1",
        )
        from .models import PlaytestRound

        self.lane_round = PlaytestRound.objects.create(
            build=self.lane_build,
            label="Lane QA",
            question="¿Comprende el intercambio?",
            closes_at=timezone.now() + timedelta(days=1),
            collection_paused=False,
        )
        self.lane_round.open()

    def post(self, body):
        body = deepcopy(body)
        body.update(
            collection_id=str(self.lane_round.collection_id),
            build_id=str(self.lane_build.pk),
            round_id=str(self.lane_round.pk),
        )
        return self.client.post("/api/playtests/v1/batches/", json.dumps(body), content_type="application/json")

    def test_two_combats_persist_and_retry_is_identical(self):
        for body in batches():
            first = self.post(body)
            self.assertEqual(first.status_code, 201, first.content)
            retry = self.post(body)
            self.assertEqual(retry.status_code, 200)
            self.assertEqual(first.json(), retry.json())
        self.assertEqual(PlaytestRun.objects.count(), 2)
        self.assertEqual(PlaytestEvent.objects.count(), sum(len(b["events"]) for b in batches()))
        self.client.force_login(self.reader)
        url = reverse("playtests:round_export", args=[self.lab.pk, self.lane_round.pk])
        result = self.client.get(url).json()
        self.assertEqual(result["summary"]["runs"], 2)
        self.assertEqual(result["summary"]["swaps"], 2)
        self.assertEqual(result["summary"]["blocked_swaps"], 1)
        self.assertEqual(result["summary"]["no_target_ultimates"], 1)
        self.assertEqual(result["summary"]["assisted_equips"], 1)
        self.assertEqual(result["summary"]["playthroughs"], 1)
        self.assertEqual(
            self.client.get(reverse("playtests:review_round", args=[self.lab.pk, self.lane_round.pk])).status_code, 200
        )
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_late_gap_fill_updates_summary_and_conflict_is_atomic(self):
        full = batches()[0]
        later = deepcopy(full)
        later["batch_id"] = str(uuid.uuid4())
        later["events"] = later["events"][4:]
        self.assertEqual(self.post(later).status_code, 201)
        run = PlaytestRun.objects.get()
        self.assertFalse(run.summary["complete"])
        beginning = deepcopy(full)
        beginning["events"] = beginning["events"][:4]
        self.assertEqual(self.post(beginning).status_code, 201)
        run.refresh_from_db()
        self.assertTrue(run.summary["complete"])
        original = deepcopy(run.summary)
        changed = deepcopy(full)
        changed["batch_id"] = str(uuid.uuid4())
        changed["events"][0]["data"]["wins_before"] = 5
        self.assertEqual(self.post(changed).status_code, 409)
        run.refresh_from_db()
        self.assertEqual(run.summary, original)

    def test_build_rejects_wrong_ruleset_for_adapter(self):
        with self.assertRaises(ValidationError):
            PlaytestBuild.objects.create(
                project=self.lab, label="wrong", source_revision="bad", adapter="laneheroes-1", ruleset="alignment-1"
            )

    def test_cached_round_reads_do_not_read_event_payloads_and_expiry_hides_cache(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.post(batches()[0])
        self.client.force_login(self.reader)
        url = reverse("playtests:round_export", args=[self.lab.pk, self.lane_round.pk])
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any("playtests_playtestevent" in q["sql"].lower() for q in queries))
        PlaytestRun.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.get(url).json()["summary"]["runs"], 0)

    def test_rebuild_is_read_only_by_default_and_matches_events(self):
        from .reporting import summarize_for
        from .summaries import observed_summary, rebuild

        self.post(batches()[0])
        run = PlaytestRun.objects.get()
        expected = summarize_for("laneheroes-1", run.events.values_list("session_id", "payload"), run.coverage)
        PlaytestRun.objects.filter(pk=run.pk).update(summary={}, summary_version="")
        self.assertEqual(rebuild()["selected"], 1)
        run.refresh_from_db()
        self.assertEqual(run.summary, {})
        self.assertEqual(rebuild(apply=True)["rebuilt"], 1)
        run.refresh_from_db()
        self.assertEqual(observed_summary(run), expected)
        self.assertEqual(rebuild(apply=True)["rebuilt"], 0)

    def test_all_private_routes_and_templates_support_lane_without_awakening_labels(self):
        self.post(batches()[0])
        run = PlaytestRun.objects.get()
        self.client.force_login(self.reader)
        for name in ("review_round", "run", "run_export"):
            args = [self.lab.pk, self.lane_round.pk] + ([run.pk] if name != "review_round" else [])
            url = reverse("playtests:" + name, args=args)
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            if name != "run_export":
                self.assertNotContains(response, "Doctrine")
                self.assertNotContains(response, "Starting region")
                self.assertNotContains(response, "up to month")
            self.client.force_login(self.stranger)
            self.assertEqual(self.client.get(url).status_code, 404)
            self.client.force_login(self.reader)

    def test_partial_capture_never_claims_a_complete_combat(self):
        body = batches()[0]
        body["coverage"] = "partial"
        body["events"][0]["type"] = "capture_started"
        body["events"][1]["data"]["mode"] = "partial"
        self.assertEqual(self.post(body).status_code, 201)
        self.assertFalse(PlaytestRun.objects.get().summary["complete"])

    def test_wrong_adapter_cannot_route_to_an_awakening_build(self):
        body = batches()[0]
        body.update(
            collection_id=str(self.round.collection_id), build_id=str(self.build.pk), round_id=str(self.round.pk)
        )
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.collection_paused = False
        self.round.save()
        self.round.open()
        response = self.client.post("/api/playtests/v1/batches/", json.dumps(body), content_type="application/json")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(PlaytestRun.objects.count(), 0)

    def test_native_godot_stream_is_received_with_exact_observed_effects(self):
        path = Path(__file__).resolve().parents[2] / "contracts/playtests/laneheroes-1/fixtures/native-stream.json"
        for body in json.loads(path.read_text()):
            self.assertEqual(self.post(body).status_code, 201)
        self.assertEqual(PlaytestRun.objects.count(), 3)
        self.assertEqual(
            sorted(run.summary["outcome"] for run in PlaytestRun.objects.all()), ["abandoned", "won", "won"]
        )
        self.assertEqual(
            sum(run.summary["counts"].get("no_target_ultimates", 0) for run in PlaytestRun.objects.all()), 1
        )

    def test_rebuild_force_uses_cursor_and_skips_expired_runs(self):
        from .summaries import rebuild

        for body in batches():
            self.post(body)
        first = rebuild(apply=True, force=True, limit=1)
        self.assertEqual(first["rebuilt"], 1)
        self.assertEqual(first["remaining"], 1)
        following = rebuild(apply=True, force=True, limit=1, after=first["next_after"])
        self.assertEqual(following["rebuilt"], 1)
        self.assertEqual(following["remaining"], 0)
        PlaytestRun.objects.update(expires_at=timezone.now() - timedelta(seconds=1), summary_version="")
        self.assertEqual(rebuild(apply=True)["rebuilt"], 0)

    def test_rebuild_cli_has_help_dry_run_json_and_invalid_input(self):
        from io import StringIO

        from django.core.management import CommandError, call_command

        out = StringIO()
        call_command("rebuild_playtest_summaries", dry_run=True, stdout=out)
        self.assertEqual(json.loads(out.getvalue())["mode"], "dry_run")
        with self.assertRaises(CommandError):
            call_command("rebuild_playtest_summaries", limit=0)

    def test_previous_receiver_can_insert_a_run_without_new_summary_columns(self):
        from django.db import connection

        from .models import PlaytestTester

        tester = PlaytestTester.objects.create(round=self.lane_round, client_id=uuid.uuid4())
        identifier = uuid.uuid4()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO playtests_playtestrun (project_id, round_id, tester_id, client_id, coverage, first_received_at, expires_at, has_gaps) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                [
                    self.lab.pk if connection.vendor == "postgresql" else self.lab.pk.hex,
                    self.lane_round.pk if connection.vendor == "postgresql" else self.lane_round.pk.hex,
                    tester.pk,
                    identifier if connection.vendor == "postgresql" else identifier.hex,
                    "partial",
                    timezone.now(),
                    timezone.now() + timedelta(days=1),
                    True,
                ],
            )
        run = PlaytestRun.objects.get(client_id=identifier)
        self.assertEqual(run.summary, {})
        self.assertEqual(run.summary_version, "")
