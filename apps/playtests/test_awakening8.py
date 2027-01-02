"""WebGL reception and review for the optional Awakening package."""

from datetime import timedelta
import json

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from adapters_builtin.awakening_tags import choice_label, event_title

from .configuration import set_collection
from .contract import ROOT, compact
from .models import PlaytestBuild, PlaytestRound, PlaytestRun
from .summaries import rebuild_one
from .tests import ProjectFixture

ORIGIN = "https://html-classic.itch.zone"
ENDPOINT = "/api/playtests/v1/batches/"


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True, PLAYTESTS_ALLOWED_ORIGINS=[ORIGIN])
class AwakeningReceiverTests(ProjectFixture):
    def prepare(self, adapter="awakening-8", ruleset="alignment-10", fixture="page.json"):
        build = PlaytestBuild.objects.create(
            project=self.lab, label="Synthetic", source_revision="test", adapter=adapter, ruleset=ruleset
        )
        self.round = PlaytestRound.objects.create(
            build=build,
            label="Synthetic",
            question="Which choices were available?",
            is_test=True,
            browser_origin=ORIGIN,
            require_browser_origin=True,
            closes_at=timezone.now() + timedelta(days=1),
        )
        self.batch = json.loads((ROOT / adapter / "fixtures" / fixture).read_text())
        self.batch["events"][0]["data"]["ruleset"] = ruleset
        self.batch.update(
            collection_id=str(self.round.collection_id), build_id=str(build.pk), round_id=str(self.round.pk)
        )

    def post(self):
        return self.client.post(ENDPOINT, compact(self.batch), content_type="application/json", HTTP_ORIGIN=ORIGIN)

    def receive_and_rebuild(self):
        set_collection(self.round, "open")
        first = self.post()
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(first["Access-Control-Allow-Origin"], ORIGIN)
        retry = self.post()
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(first.json(), retry.json())
        run = PlaytestRun.objects.get()
        self.assertEqual(run.events.count(), len(self.batch["events"]))
        summary = run.summary
        self.assertEqual(rebuild_one(run.pk), "rebuilt")
        run.refresh_from_db()
        self.assertEqual(run.summary, summary)
        self.client.force_login(self.reader)
        detail = reverse("playtests:run", args=[self.lab.pk, self.round.pk, run.pk])
        review = self.client.get(reverse("playtests:review_round", args=[self.lab.pk, self.round.pk]))
        self.assertContains(review, f'href="{detail}"', count=1)
        return self.client.get(detail)

    def test_v9_relic_trail_and_seal_survive_replay(self):
        self.prepare("awakening-9", "alignment-14", "relic.json")
        response = self.receive_and_rebuild()
        self.assertContains(response, "Page opened · relic")
        self.assertContains(response, "Trail from Latin America")
        self.assertContains(response, "Vale visits Africa in month 84")
        self.assertContains(response, "Diverted")
        self.assertContains(response, "Counter-ritual completed")
        report = PlaytestRun.objects.get().summary
        self.assertEqual((report["campaign"], report["reason"]), ("new", "contained"))
        self.assertEqual((report["knowledge"], report["circles"], report["containment"]), (4, 3, 48))
        review = reverse("playtests:review_round", args=[self.lab.pk, self.round.pk])
        self.assertContains(self.client.get(review), "Defeats by counter-ritual: 1")
        self.assertNotContains(self.client.get(review, {"campaign": "legacy"}), "Defeats by counter-ritual: 1")

    def test_v9_partial_capture_can_identify_a_migrated_campaign(self):
        self.prepare("awakening-9", "alignment-14", "relic.json")
        del self.batch["events"][3:]
        self.batch["events"][0]["data"]["legacy"] = True
        self.assertContains(self.receive_and_rebuild(), "This run began under previous rules.")
        self.assertEqual(PlaytestRun.objects.get().summary["campaign"], "legacy")

    def test_v9_rejects_invalid_evidence_and_early_seals_before_writing(self):
        self.prepare("awakening-9", "alignment-14", "relic.json")
        set_collection(self.round, "open")
        events = self.batch["events"]
        for source, key, value in (
            (events[0]["data"], "legacy", 0),
            (events[2]["data"], "knowledge", 5),
            (events[6]["data"], "target", "atlantis"),
            (events[6]["data"], "containment", 49),
            (events[6]["data"], "circles", 4),
            (events[6]["data"], "due", 249),
            (events[-1], "game_month", 215),
        ):
            with self.subTest(field=key):
                previous = source[key]
                source[key] = value
                self.assertEqual(self.post().status_code, 422)
                source[key] = previous
        self.assertFalse(PlaytestRun.objects.exists())

    def test_corrected_rules_keep_the_page_contract(self):
        self.prepare(ruleset="alignment-11")
        self.receive_and_rebuild()

    def test_procession_rules_keep_the_page_contract(self):
        self.prepare(ruleset="alignment-12")
        self.receive_and_rebuild()

    def test_census_transfers_keep_the_page_contract(self):
        self.prepare(ruleset="alignment-13")
        action = self.batch["events"][-1]["data"]
        action.update(action="yield_names", region="europe")
        action["spent"].update(influence=0, followers=1)
        response = self.receive_and_rebuild()
        self.assertContains(response, "Page opened · census · Latin America")
        self.assertContains(response, "yield_names · Europe")

    def test_other_supported_ruleset_is_rejected_for_this_build(self):
        self.prepare(ruleset="alignment-13")
        self.batch["events"][0]["data"]["ruleset"] = "alignment-12"
        set_collection(self.round, "open")
        response = self.post()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json(), {"error": "unsupported_version"})
        self.assertFalse(PlaytestRun.objects.exists())

    def test_browser_retry_and_page_detail(self):
        self.prepare()
        preflight = self.client.options(
            ENDPOINT,
            HTTP_ORIGIN=ORIGIN,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="content-type",
        )
        self.assertEqual(preflight.status_code, 204)
        self.assertEqual(preflight["Access-Control-Allow-Origin"], ORIGIN)
        paused = self.post()
        self.assertEqual(paused.status_code, 503)
        self.assertEqual(paused.json(), {"error": "collection_paused"})
        self.assertFalse(PlaytestRun.objects.exists())
        self.batch["events"][-2]["data"]["legal"] = ["forge_census", "keep_silent"]
        response = self.receive_and_rebuild()
        self.assertContains(response, "Page opened · census · Latin America")
        self.assertContains(response, "Offered choices: forge_census, yield_names, keep_silent")
        self.assertContains(response, "Affordable choices: forge_census, keep_silent")
        self.assertContains(response, "forge_census · Latin America")

    def test_no_action_or_affordable_choice_is_required_to_record_a_page(self):
        self.prepare()
        self.batch["events"].pop()
        self.batch["events"][-1]["data"]["legal"] = []
        response = self.receive_and_rebuild()
        self.assertContains(response, "Affordable choices: None")
        self.assertFalse(PlaytestRun.objects.get().summary["complete"])

    def test_unoffered_choice_is_rejected_before_storage(self):
        self.prepare(fixture="legal-not-offered.json")
        set_collection(self.round, "open")
        response = self.post()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json(), {"error": "schema_invalid"})
        self.assertFalse(PlaytestRun.objects.exists())

    def test_existing_alignment_9_build_still_accepts_v7(self):
        self.prepare("awakening-7", "alignment-9", "whisper.json")
        self.assertContains(self.receive_and_rebuild(), "whisper · Latin America")

    def test_first_power_keeps_recorded_action_ids_and_unknowns_separate(self):
        self.assertEqual(choice_label("whisper", "first_action"), "whisper")
        self.assertEqual(choice_label(None, "first_action"), "Unknown")

    def test_deep_powers_render_as_threat_responses(self):
        for power, label in (("prophecy", "Diverted"), ("devour", "Devoured")):
            with self.subTest(power=power):
                event = {"type": "threat_resolved", "data": {"region": "latin_america", "response": power}}
                self.assertIn(label, event_title(event))
