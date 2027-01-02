"""The public, configurable path: strict admission, replay and native setup forms."""

from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
from typing import Any
import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation

from apps.core.models import MaintenanceHeartbeat
from apps.registry.models import Studio
from playtest_lab.client_config import validate_config
from playtest_lab.definitions import DEFAULT_DEFINITION, validate_definition, validate_events

from .collection import clear_retention_cache, collection_error
from .models import PlaytestBudget, PlaytestBuild, PlaytestRateWindow, PlaytestRound, PlaytestRun, PlaytestTester
from .operations import retention_problems
from .replay import replay
from .retention import purge
from .summaries import rebuild_one
from .tests import ProjectFixture

ROOT = Path(__file__).resolve().parents[2]


class FirstGameTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("operator"))
        self.url = reverse("playtests:new_game")

    def test_first_game_defaults_to_its_title_then_requires_a_studio_choice(self):
        self.assertNotContains(self.client.get(self.url), "Existing studio")
        self.assertEqual(self.client.post(self.url, {"title": "Garden"}).status_code, 302)
        studio = Studio.objects.get()
        self.assertEqual(studio.name, "Garden")
        self.assertContains(self.client.post(self.url, {"title": "Lake"}), "Choose a studio")
        self.assertEqual(self.client.post(self.url, {"title": "Lake", "studio": studio.pk}).status_code, 302)
        self.assertEqual(Studio.objects.count(), 1)

    @override_settings(PLAYTESTS_LOCAL_ONLY=True)
    def test_tutorial_from_title_is_paused_and_ignores_custom_round_fields(self):
        home = self.client.get(reverse("playtests:index"))
        self.assertContains(home, "Connect your first game")
        self.assertNotContains(home, "You have no assigned games")
        self.assertContains(
            self.client.get(self.url, HTTP_ACCEPT_LANGUAGE="es"), "Preparar prueba de ejemplo (Unity / Godot)"
        )
        data = {"title": "Garden", "tutorial": "1", "human_playtest": "on", "comments_enabled": "on"}
        result = self.client.post(self.url, data)
        round_ = PlaytestRound.objects.get()
        lab = round_.build.project
        self.assertRedirects(result, reverse("playtests:connect", args=[lab.pk, round_.pk]))
        self.assertEqual(round_.build.telemetry_definition, DEFAULT_DEFINITION)
        self.assertTrue(round_.is_test and round_.collection_paused)
        self.assertFalse(round_.comments_enabled)
        self.assertIsNone(round_.opened_at)
        self.assertAlmostEqual((round_.closes_at - timezone.now()).total_seconds(), 7 * 86400, delta=30)
        self.assertContains(self.client.get(result.url), "Choose Playtest Lab JSON")
        self.assertNotContains(self.client.get(result.url), 'value="pause"')
        self.client.post(result.url, {"action": "open"})
        opened = self.client.get(result.url)
        self.assertNotContains(opened, 'value="open"')
        self.assertContains(opened, 'value="pause"')
        config = self.client.get(reverse("playtests:client_config", args=[lab.pk, round_.pk])).json()
        self.assertEqual(config["label_status"], "final")
        self.assertEqual(config["definition"], DEFAULT_DEFINITION)
        self.assertNotContains(self.client.get(reverse("playtests:review_project", args=[lab.pk])), "human playtesters")
        another = reverse("playtests:new_round", args=[lab.pk, round_.build_id])
        self.client.post(another, {"label": "More", "days": 1, "question": "Ready?", "human_playtest": "on"})
        self.assertTrue(PlaytestRound.objects.get(label="More").is_test)

    def test_first_studio_name_can_be_overridden(self):
        self.assertEqual(self.client.post(self.url, {"title": "Garden", "studio_name": "North"}).status_code, 302)
        self.assertEqual(Studio.objects.get().name, "North")


class DefinitionTests(SimpleTestCase):
    def test_custom_events_use_their_own_schema_and_current_build_definition(self):
        definition = {
            **DEFAULT_DEFINITION,
            "events": [
                {"name": "jump", "fields": [{"name": "high", "type": "boolean"}]},
                {"name": "land", "fields": []},
            ],
        }
        event: dict[str, Any] = {"type": "custom_event", "data": {"name": "jump", "properties": {"high": True}}}
        validate_events(definition, [event])
        names: tuple[object, ...] = ("land", "unknown", None, [])
        for name in names:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "event_properties_invalid"):
                validate_events(definition, [{**event, "data": {**event["data"], "name": name}}])
        definition["events"][0]["fields"] = []
        with self.assertRaisesRegex(ValueError, "event_properties_invalid"):
            validate_events(definition, [event])
        definition["events"].append({"name": "land", "fields": []})
        with self.assertRaisesRegex(ValueError, "duplicate_event_name"):
            validate_events(definition, [])

    def test_closed_definitions_and_property_types(self):
        definition: dict[str, Any] = {
            **deepcopy(DEFAULT_DEFINITION),
            "events": [
                {
                    "name": "level_finished",
                    "fields": [
                        {"name": "level", "type": "enum", "choices": ["one", "two"]},
                        {"name": "won", "type": "boolean"},
                        {"name": "coins", "type": "integer", "min": 0, "max": 10},
                    ],
                }
            ],
        }
        event: dict[str, Any] = {
            "type": "custom_event",
            "data": {"name": "level_finished", "properties": {"level": "one", "won": True, "coins": 2}},
        }
        validate_events(definition, [event])
        for change in ({"coins": True}, {"coins": 11}, {"level": "email@example.invalid"}, {"email": "x"}):
            altered = deepcopy(event)
            altered["data"]["properties"].update(change)
            with self.assertRaises(ValueError):
                validate_events(definition, [altered])
        for bad in (
            {**definition, "code": "import os"},
            {**definition, "events": definition["events"] * 2},
            {**definition, "checkpoints": ["intro", "intro"]},
            {**definition, "checkpoints": ["intro\n"]},
        ):
            with self.assertRaises(ValueError):
                validate_definition(bad)


@override_settings(
    PLAYTESTS_COLLECTION_ENABLED=True,
    PUBLIC_BASE_URL="https://playtests.example.invalid",
    PLAYTESTS_OPERATOR_CONTACT="mailto:playtests@example.invalid",
)
class StandardTests(ProjectFixture):
    def setUp(self):
        self.standard_build = PlaytestBuild.objects.create(
            project=self.lab,
            label="Unity tutorial",
            source_revision="unity-1",
            adapter="standard-1",
            ruleset="standard-1",
            telemetry_definition=deepcopy(DEFAULT_DEFINITION),
        )
        self.standard_round = self.lab.builds.get(pk=self.standard_build.pk).rounds.create(
            label="Tutorial",
            question="Where do players stop?",
            closes_at=timezone.now() + timedelta(days=2),
            collection_paused=False,
        )
        self.standard_round.open()
        self.body = json.loads((ROOT / "contracts/playtests/standard-1/batch.json").read_text())
        self.body.update(
            collection_id=str(self.standard_round.collection_id),
            round_id=str(self.standard_round.pk),
            build_id=str(self.standard_build.pk),
        )

    def post(self, body):
        return self.client.post("/api/playtests/v1/batches/", json.dumps(body), content_type="application/json")

    @override_settings(MAINTENANCE_MAX_AGE_MINUTES=15)
    def test_retention_pauses_uploads_before_writes_and_recovers(self):
        self.addCleanup(cache.clear)
        self.client.force_login(self.operator)
        connect = reverse("playtests:connect", args=[self.lab.pk, self.standard_round.pk])
        old = timezone.now() - timedelta(minutes=16)

        def assert_blocked(problem):
            clear_retention_cache()
            self.assertEqual(self.client.get("/readyz/").json()["problems"], [problem])
            response = self.post(self.body)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), {"error": "collection_paused"})
            self.assertEqual(response["Retry-After"], "120")
            self.assertFalse(PlaytestRateWindow.objects.exists())
            self.assertFalse(PlaytestRun.objects.filter(round=self.standard_round).exists())
            with self.assertNumQueries(0):
                self.assertEqual(collection_error(self.standard_round, project=self.lab).status, 503)

        beats = MaintenanceHeartbeat.objects.all()
        beats.update(last_success_at=old)
        assert_blocked("playtest_purge_stale")
        page = self.client.get(connect)
        self.assertContains(page, 'role="alert"')
        self.assertContains(page, "retention maintenance failed or is overdue")
        self.assertNotContains(page, "Uploads enabled")
        with translation.override("es"):
            es_page = self.client.get(connect, HTTP_ACCEPT_LANGUAGE="es")
            self.assertContains(es_page, 'role="alert"')
            self.assertContains(es_page, "la purga de datos falló o está atrasada")
        self.client.force_login(self.reader)
        reader_page = self.client.get(connect)
        self.assertNotContains(reader_page, "playtest_status --check")
        self.assertNotContains(reader_page, "Uploads enabled")
        self.client.force_login(self.operator)

        beats.update(last_success_at=timezone.now(), last_failures="blocked_runs")
        assert_blocked("playtest_purge_failed")
        beats.update(last_failures="")
        closed_past = timezone.now() - timedelta(days=20)
        other = self.standard_build.rounds.create(
            label="Older round",
            question="Ready?",
            opened_at=closed_past - timedelta(days=5),
            closes_at=closed_past,
            closed_at=closed_past,
        )
        PlaytestBudget.objects.get_or_create(project=self.lab)
        tester = PlaytestTester.objects.create(round=other, client_id=uuid.uuid4())
        PlaytestRun.objects.create(
            project=self.lab, round=other, tester=tester, client_id=uuid.uuid4(), coverage="partial", expires_at=old
        )
        assert_blocked("playtest_retention_backlog")
        # A real successful purge pass deletes the overdue run, refreshes the heartbeat, and clears the cache.
        purged = purge(apply=True)
        self.assertTrue(purged["complete"])
        self.assertEqual(purged["deleted_runs"], 1)
        self.assertEqual(self.client.get("/readyz/").status_code, 200)
        self.assertEqual(self.post(self.body).status_code, 201)
        recovered_page = self.client.get(connect)
        self.assertContains(recovered_page, "Done</strong> · Server accepts uploads")
        self.assertNotContains(recovered_page, "retention maintenance failed or is overdue")
        self.assertNotContains(recovered_page, 'role="alert"')

    @override_settings(MAINTENANCE_MAX_AGE_MINUTES=15)
    def test_fresh_install_retention_gate_matches_collection_state(self):
        self.addCleanup(cache.clear)
        MaintenanceHeartbeat.objects.all().delete()
        clear_retention_cache()
        self.client.force_login(self.operator)
        connect = reverse("playtests:connect", args=[self.lab.pk, self.standard_round.pk])

        # Fresh install with collection disabled and no stored data is not blocked by retention.
        with override_settings(PLAYTESTS_COLLECTION_ENABLED=False):
            self.assertEqual(retention_problems(), [])
            self.assertEqual(self.client.get("/readyz/").status_code, 200)
            page = self.client.get(connect)
            self.assertContains(page, "Server collection is disabled.")
            self.assertNotContains(page, "retention maintenance failed or is overdue")

        # Enabling collection without a purge heartbeat blocks uploads until the first purge pass succeeds.
        clear_retention_cache()
        blocked = self.post(self.body)
        self.assertEqual(blocked.status_code, 503)
        self.assertEqual(blocked.json(), {"error": "collection_paused"})
        self.assertEqual(blocked["Retry-After"], "120")
        self.assertTrue(purge(apply=True)["complete"])
        self.assertEqual(self.post(self.body).status_code, 201)

    @override_settings(PLAYTESTS_ALLOWED_ORIGINS=[])
    def test_connection_checklist_polls_until_the_first_upload_and_names_the_next_step(self):
        self.client.force_login(self.operator)
        connect = reverse("playtests:connect", args=[self.lab.pk, self.standard_round.pk])
        # The origin is frozen with the label; a direct update stands in for a round created with it.
        rounds = type(self.standard_round).objects.filter(pk=self.standard_round.pk)
        rounds.update(browser_origin="https://game.example.invalid")
        waiting = self.client.get(connect)
        # Do not poll while the round cannot accept uploads yet (avoids disrupting keyboard focus).
        self.assertNotContains(waiting, "hx-trigger")
        self.assertContains(waiting, "Done</strong> · Round is open")
        self.assertContains(
            waiting, "Ask the operator to add https://game.example.invalid to PLAYTESTS_ALLOWED_ORIGINS."
        )
        self.assertContains(waiting, "To do</strong> · First upload received")
        self.assertNotContains(waiting, "Open reference run")
        # A server-wide problem is announced once on load; the silent poll repeats the text without the alert.
        with override_settings(PLAYTESTS_COLLECTION_ENABLED=False):
            self.assertContains(self.client.get(connect), 'role="alert"')
            polled = self.client.get(connect, HTTP_HX_REQUEST="true")
            self.assertContains(polled, "Server collection is disabled.")
            self.assertNotContains(polled, 'role="alert"')
            for element in ("lab-checklist", "lab-label-status", "lab-label-card"):
                self.assertContains(polled, f'id="{element}"')
            self.assertNotContains(polled, "Connect your game")
        rounds.update(browser_origin="")
        ready_wait = self.client.get(connect)
        self.assertContains(ready_wait, "hx-trigger=\"every 5s [document.visibilityState === 'visible']\"")
        self.assertContains(ready_wait, 'hx-select-oob="#lab-label-status,#lab-label-card"')
        self.assertContains(ready_wait, "Ready to receive uploads. Waiting for the first run.")
        self.assertNotContains(ready_wait, "Not ready yet.")
        # Open/pause form stays outside the HTMX-swapped #lab-checklist container.
        html = ready_wait.content.decode()
        self.assertGreater(html.index('id="lab-pause"'), html.index("</div>", html.index('id="lab-checklist"')))
        self.assertEqual(self.post(self.body).status_code, 201)
        received = self.client.get(connect)
        self.assertNotContains(received, "hx-trigger")
        self.assertContains(received, "Done</strong> · First upload received")
        self.assertContains(received, "All set.")
        self.assertContains(received, "Open reference run")

    def test_ingestion_retry_rebuild_and_private_report_agree(self):
        first = self.post(self.body)
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(self.post(self.body).json(), first.json())
        run = PlaytestRun.objects.get(round=self.standard_round)
        self.assertEqual(run.summary["outcome"], "completed")
        self.assertEqual(len(run.summary["checkpoints"]), 3)
        summary = run.summary
        PlaytestRun.objects.filter(pk=run.pk).update(summary={}, summary_version="")
        rebuild_one(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.summary, summary)
        self.client.force_login(self.reader)
        response = self.client.get(reverse("playtests:round_export", args=[self.lab.pk, self.standard_round.pk]))
        data = response.json()
        self.assertEqual(data["summary"]["finished"], 1)
        self.assertEqual(data["summary"]["transitions"][0]["median_ms"], 1000)
        self.assertEqual(data["telemetry_definition"], DEFAULT_DEFINITION)
        self.assertFalse(data["is_test"])
        self.assertContains(
            self.client.get(reverse("playtests:review_round", args=[self.lab.pk, self.standard_round.pk])),
            "Checkpoints reached",
        )
        self.assertContains(
            self.client.get(
                reverse("playtests:review_round", args=[self.lab.pk, self.standard_round.pk]), HTTP_ACCEPT_LANGUAGE="es"
            ),
            "<td>Completada</td>",
            html=True,
        )

    @override_settings(PLAYTESTS_INGESTION_LIMITS={"cohort_limit": 2})
    def test_coverage_counts_only_current_summaries_in_the_selected_sample(self):
        self.client.force_login(self.reader)
        args = [self.lab.pk, self.standard_round.pk]
        review = reverse("playtests:review_round", args=args)
        export = reverse("playtests:round_export", args=args)
        # Oldest first. The expired run and the oldest complete run fall outside the sample.
        for kind in ("complete", "partial", "pending", "expired"):
            body = deepcopy(self.body)
            for key in ("run_id", "tester_id", "batch_id", "session_id"):
                body[key] = str(uuid.uuid4())
            for event in body["events"]:
                event["event_id"] = str(uuid.uuid4())
            if kind == "partial":
                body["coverage"] = "partial"
                body["events"].pop(0)
                for index, event in enumerate(body["events"], 1):
                    event["sequence"] = index
            self.assertEqual(self.post(body).status_code, 201)
            run = PlaytestRun.objects.filter(client_id=body["run_id"])
            if kind == "pending":
                run.update(summary_version="")
                pending = body["tester_id"]
            elif kind == "expired":
                run.update(expires_at=timezone.now() - timedelta(seconds=1))

        page = self.client.get(review)
        summary = page.context["summary"]
        self.assertEqual((summary["total_runs"], summary["runs"], summary["observed_runs"]), (3, 2, 1))
        self.assertEqual(summary["summary_unavailable"], 1)
        self.assertEqual((summary["complete_runs"], summary["partial_runs"], summary["runs_with_gaps"]), (0, 1, 0))
        self.assertContains(page, "Endings received</dt><dd>1 / 1")
        self.assertContains(page, "Full coverage</dt><dd>0 / 1")
        self.assertContains(self.client.get(review, HTTP_ACCEPT_LANGUAGE="es"), "Cobertura parcial</dt><dd>1 / 1")
        data = self.client.get(export).json()
        self.assertEqual(len(data["runs"]), 3)
        self.assertEqual(data["summary"], {**summary, "summary_filter_exclusions": 0})
        with CaptureQueriesContext(connection) as queries:
            download = self.client.get(reverse("playtests:round_aggregates", args=args)).json()
        self.assertFalse(any("playtests_playtesttester" in query["sql"] for query in queries))
        self.assertEqual(download["summary"]["testers"], 2)
        self.assertFalse(download["is_test"])
        self.assertEqual(download["summary"], summary)

        pending_page = self.client.get(review, {"tester": pending})
        self.assertContains(pending_page, "No current summaries in this sample")
        self.assertNotContains(pending_page, "Endings received")
        self.assertNotContains(pending_page, "0 / 0")

    def test_aggregate_download_requires_project_access_and_an_unfiltered_round(self):
        args = [self.lab.pk, self.standard_round.pk]
        url = reverse("playtests:round_aggregates", args=args)
        review = reverse("playtests:review_round", args=args)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.reader)
        other = reverse("playtests:round_aggregates", args=[self.other_lab.pk, self.standard_round.pk])
        self.assertEqual(self.client.get(other).status_code, 404)
        self.assertEqual(self.client.post(url).status_code, 405)
        response = self.client.get(url)
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="playtest-aggregates.json"')
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response.json()["summary"]["total_runs"], 0)

        self.assertEqual(self.post(self.body).status_code, 201)
        page = self.client.get(review)
        self.assertContains(page, f'href="{url}"')
        self.assertContains(page, "Download aggregates only")
        es = self.client.get(review, HTTP_ACCEPT_LANGUAGE="es")
        self.assertContains(es, "Descargar solo agregados")
        self.assertContains(es, "Descargar detalle por partida")
        self.assertContains(es, "muestras pequeñas")
        tester = self.body["tester_id"]
        filtered = self.client.get(review, {"tester": tester})
        self.assertNotContains(filtered, f'href="{url}"')
        self.assertContains(filtered, "View all")
        for value in (tester, "invalid", [tester, ""]):
            rejected = self.client.get(url, {"tester": value})
            self.assertEqual(rejected.status_code, 400)
            self.assertNotIn("Content-Disposition", rejected)
            self.assertNotIn(tester.encode(), rejected.content)
        detail = self.client.get(reverse("playtests:round_export", args=args), {"tester": tester}).json()
        self.assertEqual(detail["runs"][0]["tester_id"], tester)

    def test_standard_event_is_closed_and_validates_shared_fields_before_admission(self):
        changes: tuple[dict[str, Any], ...] = ({"extra": 0}, {"clock": {}}, {"event_id": "invalid"}, {"sequence": 0})
        for change in changes:
            with self.subTest(change=change):
                batch = deepcopy(self.body)
                batch["events"][0].update(change)
                self.assertEqual(self.post(batch).status_code, 422)
        self.assertFalse(PlaytestRateWindow.objects.exists())

    def test_undeclared_event_rejected_without_writing_a_run(self):
        self.body["events"][1]["data"]["name"] = "not_declared"
        self.assertEqual(self.post(self.body).status_code, 422)
        self.assertFalse(PlaytestRun.objects.exists())

    def test_unity_generated_fixture_is_accepted_and_property_names_do_not_shadow_template_methods(self):
        config = json.loads((ROOT / "contracts/playtests/standard-1/unity-configuration.json").read_text())
        config["definition"]["events"].append(
            {"name": "choice", "fields": [{"name": "items", "type": "enum", "choices": ["items"]}]}
        )
        build = PlaytestBuild.objects.create(
            project=self.lab,
            label="C#",
            source_revision="csharp-fixture",
            adapter="standard-1",
            ruleset="standard-1",
            telemetry_definition=config["definition"],
        )
        round_ = build.rounds.create(
            label="C#", question="Fixture?", closes_at=timezone.now() + timedelta(days=1), collection_paused=False
        )
        round_.open()
        body = json.loads((ROOT / "contracts/playtests/standard-1/unity-batch.json").read_text())
        body.update(collection_id=str(round_.collection_id), round_id=str(round_.pk), build_id=str(build.pk))
        choice = deepcopy(body["events"][-1])
        choice.update(
            event_id=str(uuid.uuid4()), type="custom_event", data={"name": "choice", "properties": {"items": "items"}}
        )
        body["events"].insert(-1, choice)
        for n, event in enumerate(body["events"], 1):
            event["sequence"] = n
        self.assertEqual(self.post(body).status_code, 201)
        self.client.force_login(self.reader)
        report = self.client.get(reverse("playtests:review_round", args=[self.lab.pk, round_.pk]))
        self.assertContains(report, "items: 1")
        data = self.client.get(reverse("playtests:round_export", args=[self.lab.pk, round_.pk])).json()
        self.assertEqual(
            data["summary"]["checkpoints"],
            [{"name": "intro", "runs": 1}, {"name": "movement", "runs": 0}, {"name": "finish", "runs": 0}],
        )

    def test_gap_and_cross_session_time_are_not_invented_and_terminal_events_are_enforced(self):
        from .errors import ContractViolation

        events = deepcopy(self.body["events"])
        items = [(self.body["session_id"], event) for event in events]
        items[2] = (str(uuid.uuid4()), events[2])
        _, report, _ = replay("standard-1", items, "from_start")
        self.assertEqual(report["transitions"], {})
        items = [(self.body["session_id"], event) for event in events if event["sequence"] != 2]
        _, report, _ = replay("standard-1", items, "from_start")
        self.assertFalse(report["complete"])
        events.append({**deepcopy(events[1]), "sequence": 6})
        with self.assertRaises(ContractViolation):
            replay("standard-1", [(self.body["session_id"], event) for event in events], "from_start")

    def test_definition_is_immutable(self):
        self.standard_build.telemetry_definition["checkpoints"].append("new_step")
        with self.assertRaises(ValidationError):
            self.standard_build.save()

    def test_reader_download_is_public_settings_only_and_foreign_project_is_denied(self):
        self.client.force_login(self.reader)
        url = reverse("playtests:client_config", args=[self.lab.pk, self.standard_round.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        validate_config(response.json())
        self.assertNotContains(response, "password")
        self.assertIn("no-store", response["Cache-Control"])
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_client_config_requires_a_scheduled_close(self):
        round_ = self.standard_build.rounds.create(label="Unscheduled", question="Ready?")
        self.client.force_login(self.operator)
        response = self.client.get(reverse("playtests:client_config", args=[self.lab.pk, round_.pk]))
        self.assertContains(response, "Set a scheduled close before downloading client configuration.", status_code=400)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")
        self.assertEqual(response["Referrer-Policy"], "no-referrer")

    def test_operator_cannot_enable_uploads_for_a_revoked_round(self):
        self.standard_round.revoke()
        self.client.force_login(self.operator)
        response = self.client.post(
            reverse("playtests:connect", args=[self.lab.pk, self.standard_round.pk]), {"action": "open"}
        )
        self.assertContains(response, "This round is closed or revoked. Create another round to enable uploads.")
        self.assertContains(response, 'role="alert"')
        self.assertNotContains(response, "Uploads enabled")
        self.standard_round.refresh_from_db()
        self.assertTrue(self.standard_round.collection_paused)

    def test_operator_cannot_enable_uploads_for_a_closed_round(self):
        self.standard_round.close()
        self.standard_round.collection_paused = True
        self.standard_round.save()
        self.client.force_login(self.operator)
        response = self.client.post(
            reverse("playtests:connect", args=[self.lab.pk, self.standard_round.pk]), {"action": "open"}
        )
        self.assertContains(response, "This round is closed or revoked. Create another round to enable uploads.")
        self.assertContains(response, 'role="alert"')
        self.assertNotContains(response, "Uploads enabled")
        self.standard_round.refresh_from_db()
        self.assertTrue(self.standard_round.collection_paused)

    def test_optional_settings_reopen_on_validation_and_added_rows(self):
        self.client.force_login(self.operator)
        build_url = reverse("playtests:new_build", args=[self.lab.pk])
        self.assertContains(self.client.get(build_url), '<details id="custom-events">')
        data = {"events-TOTAL_FORMS": 1, "events-INITIAL_FORMS": 0, "events-0-field": "height"}
        self.assertContains(self.client.post(build_url, data), '<details id="custom-events" open>')
        extra = self.client.post(build_url, {**data, "more_fields": 1})
        self.assertContains(extra, '<details id="custom-events" open>')
        self.assertContains(extra, "events-1-field")
        url = reverse("playtests:new_round", args=[self.lab.pk, self.standard_build.pk])
        self.assertContains(self.client.get(url), "<details>")
        invalid = {"label": "Web", "days": 1, "question": "Ready?", "browser_origin": "https://game.example/path"}
        self.assertContains(self.client.post(url, invalid), "<details open>")

    def test_human_round_and_comment_storage_require_separate_choices(self):
        self.client.force_login(self.operator)
        url = reverse("playtests:new_round", args=[self.lab.pk, self.standard_build.pk])
        data = {"label": "Human", "question": "Ready?", "days": 2, "human_playtest": "on"}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        human = self.standard_build.rounds.get(label="Human")
        self.assertFalse(human.is_test)
        self.assertFalse(human.comments_enabled)
        human.is_test = True
        with self.assertRaises(ValidationError):
            human.save()
        data.update(label="Feedback", comments_enabled="on")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        feedback = self.standard_build.rounds.get(label="Feedback")
        feedback.open()
        self.assertTrue(json.loads(bytes(feedback.label_canonical))["comments"]["stored"])

    def test_operator_can_configure_build_and_open_separate_synthetic_round_with_csrf(self):
        url = reverse("playtests:new_build", args=[self.lab.pk])
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.client.force_login(self.operator)
        data = {
            "label": "Configured",
            "source_revision": "v2",
            "checkpoints": "intro\nfinish",
            "events-TOTAL_FORMS": "1",
            "events-INITIAL_FORMS": "0",
            "events-0-event": "jump",
            "events-0-field": "height",
            "events-0-kind": "number",
            "events-0-minimum": "0",
            "events-0-maximum": "10",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        build = PlaytestBuild.objects.get(source_revision="v2")
        self.assertEqual(build.telemetry_definition["events"][0]["name"], "jump")
        response = self.client.post(response.url, {"label": "Connection check", "question": "Synthetic?", "days": 2})
        self.assertEqual(response.status_code, 302)
        round_ = build.rounds.get()
        self.assertTrue(round_.is_test)
        self.assertFalse(round_.comments_enabled)
        self.assertTrue(round_.collection_paused)
        self.assertContains(self.client.get(response.url), "Synthetic test round")
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.operator)
        self.assertEqual(csrf.post(response.url, {"action": "open"}).status_code, 403)
        self.assertEqual(self.client.post(response.url, {"action": "open"}).status_code, 302)
        round_.refresh_from_db()
        self.assertTrue(round_.accepts_collection)

    def test_integer_bounds_require_whole_numbers_and_store_ints_and_admin_readonly_matches_model(self):
        from django.contrib.admin import site
        from django.test import RequestFactory

        self.client.force_login(self.operator)
        url = reverse("playtests:new_build", args=[self.lab.pk])
        base = {
            "label": "Int build",
            "source_revision": "v-int",
            "checkpoints": "intro",
            "events-TOTAL_FORMS": "1",
            "events-INITIAL_FORMS": "0",
            "events-0-event": "score",
            "events-0-field": "points",
            "events-0-kind": "integer",
            "events-0-minimum": "0.5",
            "events-0-maximum": "0.9",
        }
        bad = self.client.post(url, base)
        self.assertEqual(bad.status_code, 200)
        self.assertContains(bad, "Use a whole number for integer bounds.")
        good = self.client.post(url, {**base, "events-0-minimum": "0", "events-0-maximum": "10"})
        self.assertEqual(good.status_code, 302)
        saved_field = PlaytestBuild.objects.get(source_revision="v-int").telemetry_definition["events"][0]["fields"][0]
        self.assertIs(type(saved_field["min"]), int)
        self.assertIs(type(saved_field["max"]), int)
        self.assertEqual((saved_field["min"], saved_field["max"]), (0, 10))
        req = RequestFactory().get("/admin/")
        req.user = self.operator
        model_admin = site._registry[type(self.standard_round)]
        self.assertNotIn("is_test", model_admin.get_readonly_fields(req, None))
        draft = self.standard_build.rounds.create(label="Draft", question="Q?", is_test=True)
        self.assertIn("is_test", model_admin.get_readonly_fields(req, draft))
        self.assertNotIn("comments_enabled", model_admin.get_readonly_fields(req, draft))
        opened_readonly = model_admin.get_readonly_fields(req, self.standard_round)
        self.assertIn("is_test", opened_readonly)
        self.assertIn("comments_enabled", opened_readonly)


@override_settings(
    PLAYTESTS_COLLECTION_ENABLED=True,
    PUBLIC_BASE_URL="https://playtests.example.invalid",
    PLAYTESTS_OPERATOR_CONTACT="mailto:playtests@example.invalid",
)
class MaintainerRoleTests(ProjectFixture):
    """A project maintainer runs its own playtests without server-wide operator rights."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.maintainer = get_user_model().objects.create_user("maintainer", "maintainer@example.invalid")
        cls.lab.memberships.create(user=cls.maintainer, role="maintainer")

    def setUp(self):
        self.client.force_login(self.maintainer)

    def build_data(self, revision):
        return {
            "label": "Student build",
            "source_revision": revision,
            "checkpoints": "intro\nfinish",
            "events-TOTAL_FORMS": "0",
            "events-INITIAL_FORMS": "0",
        }

    def configure(self, revision, **round_data):
        response = self.client.post(reverse("playtests:new_build", args=[self.lab.pk]), self.build_data(revision))
        self.assertEqual(response.status_code, 302)
        data = {"label": "Check", "question": "Do players start?", "days": 2, **round_data}
        response = self.client.post(response.url, data)
        self.assertEqual(response.status_code, 302)
        return PlaytestBuild.objects.get(source_revision=revision).rounds.get(), response.url

    def test_tutorial_uses_project_permissions_and_preserves_custom_setup(self):
        url = reverse("playtests:new_build", args=[self.lab.pk])
        self.assertContains(self.client.get(url), "Prepare sample test (Unity / Godot)")
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(url, {"tutorial": "1"}).status_code, 403)
        self.client.force_login(self.maintainer)
        result = self.client.post(url, {"tutorial": "1"})
        build = self.lab.builds.get(adapter="standard-1")
        self.assertRedirects(result, reverse("playtests:connect", args=[self.lab.pk, build.rounds.get().pk]))
        self.assertNotContains(self.client.get(url), "Prepare sample test (Unity / Godot)")
        custom, connect = self.configure("custom")
        self.assertNotContains(self.client.get(connect), "TutorialPlaytest.unity")
        self.assertContains(self.client.get(connect), "intro, finish")
        custom.closes_at = timezone.now() - timedelta(minutes=1)
        custom.save()
        expired = self.client.get(connect)
        self.assertNotContains(expired, 'value="open"')
        self.assertContains(expired, "This round is closed.")

    def test_maintainer_configures_opens_and_pauses_a_synthetic_round_of_its_project(self):
        project_page = self.client.get(reverse("playtests:review_project", args=[self.lab.pk]))
        self.assertContains(project_page, reverse("playtests:new_build", args=[self.lab.pk]))
        round_, url = self.configure("student-1")
        page = self.client.get(url)
        self.assertContains(page, 'value="open"')
        self.assertContains(page, "Select Open round and enable uploads below.")
        with self.assertLogs("apps.playtests.setup_views", "INFO") as logs:
            self.assertEqual(self.client.post(url, {"action": "open"}).status_code, 302)
        self.assertIn(f"action=open round={round_.pk} user={self.maintainer.pk}", logs.output[0])
        round_.refresh_from_db()
        self.assertTrue(round_.accepts_collection)
        self.assertEqual(self.client.post(url, {"action": "pause"}).status_code, 302)
        round_.refresh_from_db()
        self.assertTrue(round_.collection_paused)

    def test_only_an_operator_opens_or_resumes_a_human_round(self):
        round_, url = self.configure("student-human", human_playtest="on")
        page = self.client.get(url)
        self.assertNotContains(page, 'value="open"')
        self.assertContains(page, "An operator opens rounds for human playtesters. Ask them to open this one.")
        self.assertEqual(self.client.post(url, {"action": "open"}).status_code, 403)
        round_.refresh_from_db()
        self.assertIsNone(round_.opened_at)
        self.client.force_login(self.operator)
        self.assertEqual(self.client.post(url, {"action": "open"}).status_code, 302)
        self.client.force_login(self.maintainer)
        self.assertEqual(self.client.post(url, {"action": "pause"}).status_code, 302)
        self.assertEqual(self.client.post(url, {"action": "open"}).status_code, 403)
        round_.refresh_from_db()
        self.assertTrue(round_.collection_paused)

    def test_maintainer_records_decisions_on_its_rounds(self):
        round_, _ = self.configure("student-notes")
        note = {
            "question": "Do players find the exit?",
            "evidence_summary": "Synthetic check only.",
            "limitations": "No human players.",
            "decision": "Keep the exit sign.",
            "follow_up_plan": "Repeat with players.",
        }
        response = self.client.post(reverse("playtests:review_round", args=[self.lab.pk, round_.pk]), note)
        self.assertIn(response.status_code, (200, 302))
        self.assertEqual(round_.decisions.count(), 1)

    def test_maintainer_cannot_reach_other_projects_or_operator_tools(self):
        from .permissions import can_configure, is_operator

        self.assertTrue(can_configure(self.maintainer, self.lab))
        self.assertFalse(can_configure(self.maintainer, self.other_lab))
        self.assertFalse(is_operator(self.maintainer))
        other_build = PlaytestBuild.objects.create(
            project=self.other_lab,
            label="Other",
            source_revision="other-1",
            adapter="standard-1",
            ruleset="standard-1",
            telemetry_definition=deepcopy(DEFAULT_DEFINITION),
        )
        other_round = other_build.rounds.create(
            label="Other", question="?", closes_at=timezone.now() + timedelta(days=2), is_test=True
        )
        own_round, _ = self.configure("student-own")
        forbidden = [
            ("playtests:new_build", [self.other_lab.pk], self.build_data("x")),
            ("playtests:new_round", [self.lab.pk, other_build.pk], {"label": "x", "question": "x", "days": 2}),
            ("playtests:connect", [self.lab.pk, other_round.pk], {"action": "open"}),
            ("playtests:connect", [self.other_lab.pk, own_round.pk], {"action": "open"}),
        ]
        for name, args, data in forbidden:
            with self.subTest(name=name, args=args):
                self.assertEqual(self.client.post(reverse(name, args=args), data).status_code, 404)
        other_round.refresh_from_db()
        self.assertIsNone(other_round.opened_at)
        self.assertFalse(other_build.rounds.exclude(pk=other_round.pk).exists())
        self.assertEqual(self.client.post(reverse("playtests:new_game"), {"title": "Other"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("playtests:operations")).status_code, 403)
        admin_list = self.client.get(reverse("admin:playtests_playtestmembership_changelist"))
        self.assertEqual(admin_list.status_code, 302)
        self.assertIn(reverse("admin:login"), admin_list.url)

    def test_revoked_maintainer_and_other_roles_cannot_configure(self):
        url = reverse("playtests:new_build", args=[self.lab.pk])
        for user in (self.reader, self.reviewer):
            self.client.force_login(user)
            self.assertEqual(self.client.post(url, self.build_data("denied")).status_code, 403)
        self.lab.memberships.filter(user=self.maintainer).update(is_active=False)
        self.client.force_login(self.maintainer)
        self.assertEqual(self.client.post(url, self.build_data("revoked")).status_code, 404)
        self.assertFalse(PlaytestBuild.objects.filter(source_revision__in=["denied", "revoked"]).exists())


@override_settings(
    PLAYTESTS_COLLECTION_ENABLED=True,
    PUBLIC_BASE_URL="https://playtests.example.invalid",
    PLAYTESTS_OPERATOR_CONTACT="mailto:playtests@example.invalid",
)
class GuidedFirstProjectTests(ProjectFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.maintainer = get_user_model().objects.create_user("guide-maintainer", "guide@example.invalid")
        cls.lab.memberships.create(user=cls.maintainer, role="maintainer")

    def project_url(self):
        return reverse("playtests:review_project", args=[self.lab.pk])

    def test_empty_project_shows_expanded_guide_with_one_primary_action_and_hides_build_filter(self):
        self.client.force_login(self.maintainer)
        response = self.client.get(self.project_url(), HTTP_ACCEPT_LANGUAGE="en")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<section class="lab-card lab-guide"')
        self.assertNotContains(response, '<details class="lab-card lab-guide"')
        self.assertNotContains(response, 'id="lab-build"')
        self.assertNotContains(response, "No rounds for this selection")
        self.assertContains(response, 'aria-current="step"')
        self.assertContains(response, reverse("playtests:new_build", args=[self.lab.pk]))
        self.assertEqual(response.content.decode().count("btn--primary"), 1)
        steps = response.context["guide"]["steps"]
        self.assertEqual([step["status"] for step in steps], ["current", "pending", "pending", "pending", "pending"])

        es = self.client.get(self.project_url(), HTTP_ACCEPT_LANGUAGE="es")
        self.assertContains(es, "Guía para tu primer playtest")
        self.assertContains(es, "Siguiente paso")

    def test_reader_and_reviewer_see_read_only_guide_without_buttons(self):
        for user in (self.reader, self.reviewer):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(self.project_url(), HTTP_ACCEPT_LANGUAGE="en")
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "First playtest guide")
                self.assertContains(response, "Ask a maintainer or operator")
                self.assertNotContains(response, "btn--primary")
                self.assertNotContains(response, reverse("playtests:new_build", args=[self.lab.pk]))

        build = PlaytestBuild.objects.create(
            project=self.lab,
            label="Read-only check",
            source_revision="ro-1",
            adapter="standard-1",
            ruleset="standard-1",
            telemetry_definition=deepcopy(DEFAULT_DEFINITION),
        )
        round_ = build.rounds.create(
            label="Synth",
            question="Does it connect?",
            closes_at=timezone.now() + timedelta(days=2),
            is_test=True,
        )
        self.client.force_login(self.reader)
        after_round = self.client.get(self.project_url(), HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(after_round, "Ask a maintainer or operator")
        self.assertNotContains(after_round, reverse("playtests:connect", args=[self.lab.pk, round_.pk]))

    def test_guide_marks_completed_steps_and_collapses_once_a_round_exists(self):
        self.client.force_login(self.maintainer)
        build = PlaytestBuild.objects.create(
            project=self.lab,
            label="First build",
            source_revision="guide-1",
            adapter="standard-1",
            ruleset="standard-1",
            telemetry_definition=deepcopy(DEFAULT_DEFINITION),
        )
        after_build = self.client.get(self.project_url(), HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(after_build, '<section class="lab-card lab-guide"')
        self.assertContains(after_build, 'id="lab-build"')
        self.assertContains(after_build, reverse("playtests:new_round", args=[self.lab.pk, build.pk]))
        self.assertEqual(after_build.content.decode().count("btn--primary"), 1)
        self.assertEqual(
            [step["status"] for step in after_build.context["guide"]["steps"]],
            ["done", "current", "pending", "pending", "pending"],
        )

        round_ = build.rounds.create(
            label="Synthetic check",
            question="Where do players pause?",
            closes_at=timezone.now() + timedelta(days=2),
            is_test=True,
        )
        after_round = self.client.get(self.project_url(), HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(after_round, '<details class="lab-card lab-guide">')
        self.assertNotContains(after_round, '<section class="lab-card lab-guide"')
        self.assertContains(after_round, "First playtest guide (2 of 5 completed)")
        self.assertContains(after_round, "Synthetic · 0 runs")
        self.assertContains(after_round, reverse("playtests:connect", args=[self.lab.pk, round_.pk]))
        self.assertEqual(
            [step["status"] for step in after_round.context["guide"]["steps"]],
            ["done", "done", "current", "pending", "pending"],
        )

        # Filtering an empty standard-1 build provides a direct link to create a round for it.
        empty_build = PlaytestBuild.objects.create(
            project=self.lab,
            label="Empty build",
            source_revision="guide-empty",
            adapter="standard-1",
            ruleset="standard-1",
            telemetry_definition=deepcopy(DEFAULT_DEFINITION),
        )
        filtered = self.client.get(self.project_url(), {"build": str(empty_build.pk)}, HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(filtered, reverse("playtests:new_round", args=[self.lab.pk, empty_build.pk]))
        empty_build.delete()

        round_.open()
        after_open = self.client.get(self.project_url(), HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(after_open, "Open · Paused · Synthetic · 0 runs")
        self.assertContains(after_open, "First playtest guide (3 of 5 completed)")
        self.assertEqual(
            [step["status"] for step in after_open.context["guide"]["steps"]],
            ["done", "done", "done", "current", "pending"],
        )

        tester = PlaytestTester.objects.create(round=round_, client_id=uuid.uuid4())
        PlaytestRun.objects.create(
            project=self.lab,
            round=round_,
            tester=tester,
            client_id=uuid.uuid4(),
            coverage="from_start",
            expires_at=timezone.now() + timedelta(days=30),
        )
        after_run = self.client.get(self.project_url(), HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(after_run, '<details class="lab-card lab-guide">')
        self.assertContains(after_run, "First playtest guide (4 of 5 completed)")
        self.assertContains(after_run, "Synthetic · 1 runs")
        self.assertEqual(
            [step["status"] for step in after_run.context["guide"]["steps"]],
            ["done", "done", "done", "done", "current"],
        )
        self.assertContains(after_run, "Create a round for human playtesters")

        human_round = build.rounds.create(
            label="Human playtest",
            question="Is the tutorial clear?",
            closes_at=timezone.now() + timedelta(days=2),
            is_test=False,
        )
        after_paused_human = self.client.get(self.project_url(), HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(after_paused_human, "First playtest guide (4 of 5 completed)")
        self.assertContains(after_paused_human, "Open human round connection")
        self.assertContains(after_paused_human, reverse("playtests:connect", args=[self.lab.pk, human_round.pk]))
        self.assertNotContains(after_paused_human, "Create a round for human playtesters")

        human_round.open()
        after_human = self.client.get(self.project_url(), HTTP_ACCEPT_LANGUAGE="en")
        self.assertContains(after_human, "First playtest guide (5 of 5 completed)")
        self.assertEqual(
            [step["status"] for step in after_human.context["guide"]["steps"]],
            ["done", "done", "done", "done", "done"],
        )

    def test_index_empty_state_mentions_operator_and_maintainer_account(self):
        self.client.force_login(self.stranger)
        en = self.client.get(reverse("playtests:index"), HTTP_ACCEPT_LANGUAGE="en")
        self.assertEqual(en.status_code, 200)
        self.assertContains(en, "You have no assigned games")
        self.assertContains(
            en, "can grant you access to a project. Belonging to a studio does not grant access to the Lab."
        )
        self.assertContains(en, "You need a maintainer account for a project to configure a game.")

        es = self.client.get(reverse("playtests:index"), HTTP_ACCEPT_LANGUAGE="es")
        self.assertContains(es, "Necesitas una cuenta de responsable del proyecto para configurar un juego.")
