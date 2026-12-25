from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import uuid

from django.core.exceptions import ValidationError
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import (
    PlaytestBuild,
    PlaytestComment,
    PlaytestDecision,
    PlaytestMembership,
    PlaytestRound,
    PlaytestRun,
)
from .tests import LabFixture, create_build

ROOT = Path(__file__).resolve().parents[2] / "contracts/playtests"


def ingest(client, round_, body):
    body = deepcopy(body)
    body.update(collection_id=str(round_.collection_id), build_id=str(round_.build_id), round_id=str(round_.pk))
    response = client.post("/api/playtests/v1/batches/", json.dumps(body), content_type="application/json")
    assert response.status_code in (200, 201), (response.status_code, response.content)
    return body, response


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class ReviewFixture(LabFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.other_lab.is_enabled = True
        cls.other_lab.save()
        for round_ in (cls.round, cls.other_round):
            round_.closes_at = timezone.now() + timedelta(days=1)
            round_.collection_paused = False
            round_.save()
            round_.open()
        client = Client()
        for name in ["new-run", "resumed-run", "legacy-partial-run", "gap-run", "unfinished-run", "loss-run"]:
            body = json.loads((ROOT / f"v1/fixtures/{name}.json").read_text())
            _, response = ingest(client, cls.round, body)
            if name == "new-run":
                cls.base_body = body
                cls.base_run = PlaytestRun.objects.get(client_id=body["run_id"], project=cls.lab)
                retry_body, first = ingest(client, cls.round, body)
                assert response.json() == first.json()
        for trace in json.loads((ROOT / "evidence/phase-4/awakening-streams.json").read_text()):
            for body in trace["batches"]:
                ingest(client, cls.round, body)
        missing = deepcopy(cls.base_body)
        missing.update(run_id=str(uuid.uuid4()), batch_id=str(uuid.uuid4()))
        missing["events"] = [missing["events"][-1]]
        ingest(client, cls.round, missing)
        cls.unknown_run = PlaytestRun.objects.get(client_id=missing["run_id"])
        expired = deepcopy(cls.base_body)
        expired.update(run_id=str(uuid.uuid4()), batch_id=str(uuid.uuid4()))
        ingest(client, cls.round, expired)
        cls.expired = PlaytestRun.objects.get(client_id=expired["run_id"])
        PlaytestRun.objects.filter(pk=cls.expired.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        _, _response = ingest(client, cls.other_round, cls.base_body)
        cls.foreign_run = PlaytestRun.objects.get(project=cls.other_lab)
        cls.follow_build = create_build(project=cls.lab, label="Build de seguimiento", source_revision="e5-next")
        cls.follow_round = PlaytestRound.objects.create(
            build=cls.follow_build, label="Ensayo siguiente", question="¿Mejoró el recorrido?"
        )
        # Same random tester UUID in another round must not link the rounds.
        cls.follow_round.closes_at = timezone.now() + timedelta(days=1)
        cls.follow_round.collection_paused = False
        cls.follow_round.save()
        cls.follow_round.open()
        later = deepcopy(cls.base_body)
        later.update(run_id=str(uuid.uuid4()), batch_id=str(uuid.uuid4()))
        ingest(client, cls.follow_round, later)
        cls.later_run = PlaytestRun.objects.get(client_id=later["run_id"])

    def route(self, name="review_round", *, lab=None, round_=None, run=None):
        args = [(lab or self.lab).pk]
        if name != "review_project":
            args.append((round_ or self.round).pk)
        if name in ("run", "run_export"):
            args.append((run or self.base_run).pk)
        return reverse("playtests:" + name, args=args)

    def note_data(self, **extra):
        return {
            "question": "¿Se entiende la expansión?",
            "evidence_summary": "Se observó demora antes de expandir.",
            "limitations": "Muestra pequeña y captura parcial.",
            "decision": "Aclarar el costo y el alcance.",
            "follow_up_plan": "Repetir el escenario en la build siguiente.",
            "evidence_run": self.base_run.pk,
            "follow_up_build": self.follow_build.pk,
            "follow_up_round": self.follow_round.pk,
            **extra,
        }


class ReviewAccessTests(ReviewFixture):
    def test_reader_gets_html_summary_and_metadata_endpoints_keep_json(self):
        self.client.force_login(self.reader)
        response = self.client.get(self.route())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Observed choices")
        self.assertNotContains(response, "Download aggregates only")
        self.assertEqual(self.client.get(self.route("round_aggregates")).status_code, 404)
        self.assertEqual(response.context["summary"]["runs"], 9)
        self.assertEqual(response.context["summary"]["testers"], 4)
        self.assertEqual(response.context["summary"]["finished"], 4)
        self.assertEqual(response.context["summary"]["abandoned"], 1)
        self.assertEqual(response.context["summary"]["unfinished"], 4)
        self.assertIn("projects", self.client.get(reverse("playtests:projects")).json())
        self.assertNotContains(response, "Save decision")

    def test_build_release_notes_show_escaped_on_round_and_project(self):
        self.client.force_login(self.reader)
        self.assertNotContains(self.client.get(self.route()), "Build changes")
        PlaytestBuild.objects.filter(pk=self.round.build_id).update(
            release_notes="0.3.4 · escala original\n<script>x</script>"
        )
        response = self.client.get(self.route())
        self.assertContains(response, "Build changes")
        self.assertContains(response, "0.3.4 · escala original<br>&lt;script&gt;")
        self.assertContains(self.client.get(self.route("review_project")), "Changes: 0.3.4 · escala original")

    def test_all_review_and_download_routes_scope_project_round_run(self):
        self.client.force_login(self.reader)
        for name in ("review_project", "review_round", "round_export", "run", "run_export"):
            with self.subTest(route=name):
                self.assertEqual(self.client.get(self.route(name)).status_code, 200)
                self.assertEqual(
                    self.client.get(
                        self.route(name, lab=self.other_lab, round_=self.other_round, run=self.foreign_run)
                    ).status_code,
                    404,
                )
        self.assertEqual(self.client.get(self.route("run", run=self.foreign_run)).status_code, 404)
        self.assertEqual(self.client.get(self.route("run_export", round_=self.follow_round)).status_code, 404)
        self.assertEqual(self.client.get(self.route("review_project", lab=self.third_lab)).status_code, 404)

    def test_anonymous_owner_nonmember_inactive_and_revoked_cannot_read(self):
        self.assertEqual(self.client.get(self.route("run_export")).status_code, 302)
        for user in (self.owner, self.stranger):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.route()).status_code, 404)
        self.client.force_login(self.reader)
        PlaytestMembership.objects.filter(pk=self.membership.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.route("round_export")).status_code, 404)
        PlaytestMembership.objects.filter(pk=self.membership.pk).update(is_active=True)
        self.reader.is_active = False
        self.reader.save()
        self.assertEqual(self.client.get(self.route()).status_code, 302)

    @override_settings(GA4_MEASUREMENT_ID="G-PRIVATE-TEST")
    def test_private_full_and_htmx_pages_do_not_emit_analytics_and_are_not_cached(self):
        self.client.force_login(self.reader)
        for headers in ({}, {"HTTP_HX_REQUEST": "true", "HTTP_HX_TARGET": "lab-round-content"}):
            response = self.client.get(self.route(), **headers)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            self.assertIn("noindex", response["X-Robots-Tag"])
            self.assertEqual(response["Referrer-Policy"], "no-referrer")
            self.assertNotContains(response, "G-PRIVATE-TEST")
            if not headers:
                self.assertContains(response, 'hx-history="false"')
            self.assertNotContains(response, "googletagmanager.com")
        self.assertNotContains(response, "<!DOCTYPE html>")
        self.assertContains(response, 'id="lab-round-content"')

    def test_expired_evidence_is_excluded_from_pages_counts_and_exports(self):
        self.client.force_login(self.reader)
        page = self.client.get(self.route("review_project")).context["rounds"]
        self.assertEqual({item.pk: item.run_count for item in page}, {self.round.pk: 9, self.follow_round.pk: 1})
        self.assertEqual(self.client.get(self.route("run", run=self.expired)).status_code, 404)
        self.assertEqual(self.client.get(self.route("run_export", run=self.expired)).status_code, 404)
        export = self.client.get(self.route("round_export")).json()
        self.assertNotIn(self.expired.pk, [run["id"] for run in export["runs"]])
        self.assertEqual(export["summary"]["runs"], 9)
        PlaytestRun.objects.filter(pk=self.base_run.pk).update(expires_at=timezone.now())
        self.assertEqual(self.client.get(self.route("round_export")).json()["summary"]["runs"], 8)

    def test_filters_preserve_unknowns_and_tester_links_stay_in_round(self):
        self.client.force_login(self.reader)
        unknown = self.client.get(self.route(), {"difficulty": "unknown"})
        self.assertEqual(unknown.context["summary"]["runs"], 1)
        self.assertIsNone(unknown.context["runs"][0]["first_action"])
        filtered = self.client.get(self.route("round_export"), {"difficulty": "hard"}).json()
        self.assertTrue(filtered["runs"])
        self.assertTrue(all(run["difficulty"] == "hard" for run in filtered["runs"]))
        tester = self.base_run.tester.client_id
        related = self.client.get(self.route("round_export"), {"tester": tester}).json()
        self.assertEqual(related["summary"]["runs"], 6)
        self.assertNotIn(self.later_run.pk, [run["id"] for run in related["runs"]])
        self.assertEqual(self.client.get(self.route(), {"difficulty": "bogus"}).status_code, 400)
        self.assertEqual(self.client.get(self.route("round_export"), {"tester": "not-a-uuid"}).status_code, 400)
        self.assertEqual(self.client.get(self.route(), {"tester": uuid.uuid4()}).status_code, 404)

    def test_project_build_round_picker_rejects_foreign_ids(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(self.route("review_project"), {"build": self.other_build.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.route("review_project"), {"build": "bad"}).status_code, 400)
        selected = self.client.get(self.route("review_project"), {"build": self.build.pk, "round": self.round.pk})
        self.assertRedirects(selected, self.route())
        self.assertEqual(
            self.client.get(
                self.route("review_project"), {"build": self.build.pk, "round": self.follow_round.pk}
            ).status_code,
            404,
        )

    def test_pagination_order_is_sequence_not_arrival_and_download_contains_all_events(self):
        self.client.force_login(self.reader)
        run = PlaytestRun.objects.filter(round=self.round, events__sequence__gt=100).first()
        first = self.client.get(self.route("run", run=run))
        self.assertEqual([e.sequence for e in first.context["events"]], list(range(1, 51)))
        second = self.client.get(
            self.route("run", run=run), {"page": 2}, HTTP_HX_REQUEST="true", HTTP_HX_TARGET="lab-timeline"
        )
        self.assertEqual([e.sequence for e in second.context["events"]], list(range(51, 101)))
        self.assertNotContains(second, "<!DOCTYPE html>")
        exported = self.client.get(self.route("run_export", run=run)).json()
        self.assertEqual(len(exported["events"]), run.events.count())
        self.assertEqual([e["event"]["sequence"] for e in exported["events"]], list(range(1, run.events.count() + 1)))
        self.assertEqual(self.client.get(self.route("run", run=run), {"page": 999}).status_code, 404)

    def test_golden_action_costs_match_received_data_and_comment_is_escaped(self):
        self.client.force_login(self.reader)
        exports = self.client.get(self.route("round_export")).json()
        for expected in json.loads((ROOT / "evidence/phase-4/awakening-streams.json").read_text()):
            run_id = expected["batches"][0]["run_id"]
            run = PlaytestRun.objects.get(client_id=run_id)
            report = next(row for row in exports["runs"] if row["id"] == run.pk)
            self.assertEqual(report["outcome"], expected["outcome"])
            for resource, value in expected["expected_costs"].items():
                self.assertAlmostEqual(report["spent"][resource], value)
        PlaytestComment.objects.create(
            run=self.base_run, client_id=uuid.uuid4(), text='<script>alert("private")</script>'
        )
        response = self.client.get(self.route("run"))
        self.assertNotContains(response, '<script>alert("private")</script>')
        self.assertContains(response, "&lt;script&gt;")

    def test_new_run_arriving_during_summary_does_not_change_selected_run_set(self):
        from unittest.mock import patch

        from .ingestion import receive_batch
        from .summaries import observed_summary

        self.client.force_login(self.reader)
        body = deepcopy(self.base_body)
        body.update(
            collection_id=str(self.round.collection_id),
            build_id=str(self.build.pk),
            round_id=str(self.round.pk),
            run_id=str(uuid.uuid4()),
            batch_id=str(uuid.uuid4()),
        )
        inserted = False

        def build(run, *, version):
            nonlocal inserted
            if not inserted:
                inserted = True
                receive_batch(body)
            return observed_summary(run, version=version)

        with patch("apps.playtests.cohorts.observed_summary", side_effect=build):
            response = self.client.get(self.route("round_export"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["summary"]["runs"], 9)
        self.assertEqual(self.client.get(self.route("round_export")).json()["summary"]["runs"], 10)


class DecisionTests(ReviewFixture):
    def test_follow_up_choices_load_on_demand_with_or_without_htmx(self):
        self.client.force_login(self.reviewer)
        page = self.client.get(self.route(), {"difficulty": "normal"})
        self.assertContains(page, "?difficulty=normal&amp;decision=new#lab-new-decision")
        self.assertNotContains(page, 'name="follow_up_build"')
        full = self.client.get(self.route(), {"decision": "new"})
        self.assertContains(full, 'name="follow_up_build"')
        self.assertContains(full, 'name="follow_up_round"')
        self.assertContains(full, 'id="lab-round-content"')
        headers = {"HTTP_HX_REQUEST": "true", "HTTP_HX_TARGET": "lab-new-decision"}
        fragment = self.client.get(self.route(), {"decision": "new"}, **headers)
        self.assertNotContains(fragment, 'id="lab-round-content"')
        self.assertContains(fragment, 'name="csrfmiddlewaretoken"')
        self.assertContains(fragment, f'action="{self.route()}"')
        self.assertContains(fragment, self.follow_round.label)
        self.assertNotContains(fragment, self.other_round.label)
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(self.route(), {"decision": "new"}, **headers).status_code, 403)

    def test_reader_cannot_write_reviewer_can_record_a_follow_up(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.post(self.route(), self.note_data()).status_code, 403)
        self.client.force_login(self.reviewer)
        response = self.client.post(self.route(), self.note_data())
        self.assertEqual(response.status_code, 302)
        note = PlaytestDecision.objects.get()
        self.assertEqual(note.round, self.round)
        self.assertEqual(note.created_by, self.reviewer)
        self.assertTrue(note.evidence_attached)
        self.assertEqual(note.follow_up_round, self.follow_round)
        self.assertContains(self.client.get(self.route()), "Aclarar el costo y el alcance.")

    def test_csrf_is_required_for_decisions(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.reviewer)
        self.assertEqual(client.post(self.route(), self.note_data()).status_code, 403)
        client.get(self.route())
        data = self.note_data(csrfmiddlewaretoken=client.cookies["csrftoken"].value)
        self.assertEqual(client.post(self.route(), data, HTTP_ORIGIN="null").status_code, 403)
        self.assertEqual(client.post(self.route(), data, HTTP_ORIGIN="http://testserver").status_code, 302)

    def test_foreign_or_expired_evidence_and_follow_up_are_rejected(self):
        self.client.force_login(self.reviewer)
        for changed in (
            {"evidence_run": self.foreign_run.pk},
            {"evidence_run": self.expired.pk},
            {"follow_up_build": self.other_build.pk},
            {"follow_up_round": self.other_round.pk},
            {"follow_up_round": self.round.pk},
        ):
            with self.subTest(changed=changed):
                self.assertEqual(self.client.post(self.route(), self.note_data(**changed)).status_code, 400)
        self.assertFalse(PlaytestDecision.objects.exists())
        note = PlaytestDecision(
            round=self.round,
            **{
                key: value
                for key, value in self.note_data().items()
                if key not in ("evidence_run", "follow_up_build", "follow_up_round")
            },
            evidence_run=self.foreign_run,
        )
        with self.assertRaises(ValidationError):
            note.save()

    def test_note_generalization_rejects_identifiers_and_payloads(self):
        self.client.force_login(self.reviewer)
        for text in (str(uuid.uuid4()), "tester@example.invalid", '{"clock": {"elapsed_ms": 1000}}'):
            with self.subTest(text=text):
                self.assertEqual(self.client.post(self.route(), self.note_data(evidence_summary=text)).status_code, 400)
        self.assertFalse(PlaytestDecision.objects.exists())

    def test_expiry_and_later_purge_leave_note_without_live_evidence_or_testers(self):
        self.client.force_login(self.reviewer)
        self.client.post(self.route(), self.note_data())
        PlaytestRun.objects.filter(pk=self.base_run.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        response = self.client.get(self.route())
        self.assertContains(response, "Evidence expired or removed")
        self.assertNotContains(response, f'href="{self.route("run")}"')
        # This is an isolated test of FK behavior, not implementation of retention purge.
        self.base_run.delete()
        note = PlaytestDecision.objects.get()
        self.assertIsNone(note.evidence_run_id)
        self.assertTrue(note.evidence_attached)
        self.assertEqual(note.decision, "Aclarar el costo y el alcance.")
        self.assertContains(self.client.get(self.route()), "Evidence expired or removed")

    def test_revocation_also_blocks_note_creation(self):
        self.client.force_login(self.reviewer)
        PlaytestMembership.objects.filter(project=self.lab, user=self.reviewer).update(is_active=False)
        self.assertEqual(self.client.post(self.route(), self.note_data()).status_code, 404)
        self.assertFalse(PlaytestDecision.objects.exists())

    def test_reviewer_can_edit_decision_to_attach_follow_up_and_preserves_author(self):
        self.client.force_login(self.reviewer)
        initial = self.note_data(follow_up_build="", follow_up_round="")
        self.assertEqual(self.client.post(self.route(), initial).status_code, 302)
        note = PlaytestDecision.objects.get()
        edit_url = reverse("playtests:edit_decision", args=[self.lab.pk, self.round.pk, note.pk])
        self.assertContains(self.client.get(self.route()), edit_url)
        # Anonymous, stranger, cross-round, and reader cannot edit.
        self.client.logout()
        self.assertEqual(self.client.get(edit_url).status_code, 302)
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(edit_url).status_code, 404)
        self.client.force_login(self.reader)
        self.assertNotContains(self.client.get(self.route()), edit_url)
        self.assertEqual(self.client.get(edit_url).status_code, 403)
        self.assertEqual(self.client.post(edit_url, self.note_data()).status_code, 403)
        # Reviewer can update text and attach a follow-up round; author stays original when operator edits later.
        self.client.force_login(self.reviewer)
        wrong_round = reverse("playtests:edit_decision", args=[self.lab.pk, self.follow_round.pk, note.pk])
        self.assertEqual(self.client.get(wrong_round).status_code, 404)
        bad = self.client.post(edit_url, self.note_data(evidence_summary="tester@example.invalid"))
        self.assertEqual(bad.status_code, 400)
        self.client.force_login(self.operator)
        page = self.client.get(edit_url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page["Cache-Control"], "private, no-store")
        self.assertEqual(page["X-Robots-Tag"], "noindex, nofollow")
        updated = self.note_data(decision="Revisar el ritmo tras la prueba.", follow_up_build="")
        saved = self.client.post(edit_url, updated)
        self.assertRedirects(saved, f"{self.route()}#decision-{note.pk}")
        note.refresh_from_db()
        self.assertEqual(note.created_by, self.reviewer)
        self.assertEqual(note.decision, "Revisar el ritmo tras la prueba.")
        self.assertEqual(note.follow_up_round, self.follow_round)
        self.assertEqual(note.follow_up_build, self.follow_build)
        self.assertEqual(note.evidence_run, self.base_run)

    def test_editing_decision_after_evidence_expires_hides_expired_id_and_preserves_flag(self):
        self.client.force_login(self.reviewer)
        self.assertEqual(
            self.client.post(self.route(), self.note_data(follow_up_build="", follow_up_round="")).status_code, 302
        )
        note = PlaytestDecision.objects.get()
        PlaytestRun.objects.filter(pk=self.base_run.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        edit_url = reverse("playtests:edit_decision", args=[self.lab.pk, self.round.pk, note.pk])
        page = self.client.get(edit_url)
        self.assertEqual(page.status_code, 200)
        self.assertIsNone(page.context["form"].initial.get("evidence_run"))
        self.assertNotRegex(page.content.decode(), r'name="evidence_run"[^>]*value=')
        saved = self.client.post(edit_url, self.note_data(evidence_run="", follow_up_build=""))
        self.assertRedirects(saved, f"{self.route()}#decision-{note.pk}")
        note.refresh_from_db()
        self.assertIsNone(note.evidence_run_id)
        self.assertTrue(note.evidence_attached)
        self.assertEqual(note.follow_up_round, self.follow_round)

    def test_account_navigation_password_change_and_sign_out(self):
        self.reader.set_password("OldPass-98765!")
        self.reader.save()
        self.client.force_login(self.reader)
        index = self.client.get(reverse("playtests:index"))
        self.assertContains(index, reverse("password_change"))
        self.assertContains(index, reverse("logout"))
        self.assertContains(index, "Sign out")
        form_page = self.client.get(reverse("password_change"))
        self.assertEqual(form_page.status_code, 200)
        self.assertNotContains(form_page, "Django administration")
        changed = self.client.post(
            reverse("password_change"),
            {
                "old_password": "OldPass-98765!",
                "new_password1": "NewPass-54321!",
                "new_password2": "NewPass-54321!",
            },
        )
        self.assertRedirects(changed, reverse("password_change_done"))
        self.assertContains(self.client.get(reverse("password_change_done")), "Your password has been updated.")
        signed_out = self.client.post(reverse("logout"))
        self.assertRedirects(signed_out, reverse("login"))
