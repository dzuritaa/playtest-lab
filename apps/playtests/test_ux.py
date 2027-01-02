"""Focused regression tests for panel UX, language switcher, pairing and player labels."""

from datetime import timedelta
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import uuid

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.playtests.cloud.forms import StudioForm
from apps.playtests.configuration import DEFAULT_DEFINITION
from apps.playtests.distribution import cleanup_expired_archives
from apps.playtests.forms import RoundFilterForm
from apps.playtests.models import (
    PlaytestAccessToken,
    PlaytestBuild,
    PlaytestMembership,
    PlaytestProject,
    PlaytestRound,
    PlaytestRun,
    PlaytestTester,
)
from apps.registry.models import Project, Studio

User = get_user_model()


class UxImprovementsTests(TestCase):
    def setUp(self):
        self.operator = User.objects.create_user(
            username="ux-op", password="secret-password", is_staff=True, is_superuser=True
        )
        self.studio = Studio.objects.create(slug="ux-studio", name="UX Studio")
        self.project = Project.objects.create(studio=self.studio, slug="ux-game", title="UX Game")
        self.lab = PlaytestProject.objects.create(project=self.project, is_enabled=True)
        PlaytestMembership.objects.create(user=self.operator, project=self.lab, role=PlaytestMembership.Role.MAINTAINER)
        self.build = PlaytestBuild.objects.create(
            project=self.lab,
            adapter="standard-1",
            source_revision="ux-1",
            label="0.1.0",
            ruleset="standard-1",
            telemetry_definition=DEFAULT_DEFINITION,
        )
        self.draft_round = PlaytestRound.objects.create(
            build=self.build,
            label="Paused round",
            question="Does onboarding work?",
            is_test=True,
            collection_paused=True,
            closes_at=timezone.now() + timedelta(days=3),
        )
        self.client.force_login(self.operator)

    def test_language_switcher_toggles_spanish_and_english(self):
        index_url = reverse("playtests:index")
        response = self.client.post(
            reverse("set_language"),
            {"language": "es", "next": index_url},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<html lang="es">')
        self.assertContains(response, "Tus juegos")

        response_en = self.client.post(
            reverse("set_language"),
            {"language": "en", "next": index_url},
            follow=True,
        )
        self.assertEqual(response_en.status_code, 200)
        self.assertContains(response_en, '<html lang="en">')

    def test_draft_download_is_tucked_inside_details_not_primary_button(self):
        connect_url = reverse("playtests:connect", args=[self.lab.pk, self.draft_round.pk])
        response = self.client.get(connect_url)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        config_href = reverse("playtests:client_config", args=[self.lab.pk, self.draft_round.pk])
        self.assertIn(config_href, html)
        details_start = html.index('id="lab-cli-draft"')
        self.assertGreater(html.index(config_href), details_start)

    def test_pair_page_handles_missing_valid_and_invalid_round_query(self):
        pair_url = reverse("playtests:pair", args=[self.lab.pk])
        plain = self.client.get(pair_url)
        self.assertEqual(plain.status_code, 200)
        self.assertContains(plain, 'data-copy-target="lab-server"')
        self.assertContains(plain, 'data-copy-target="lab-project"')
        self.assertNotContains(plain, "Back to round setup")

        valid = self.client.get(f"{pair_url}?round={self.draft_round.pk}")
        self.assertEqual(valid.status_code, 200)
        self.assertContains(valid, reverse("playtests:connect", args=[self.lab.pk, self.draft_round.pk]))

        invalid = self.client.get(f"{pair_url}?round=not-a-uuid")
        self.assertEqual(invalid.status_code, 200)
        self.assertNotContains(invalid, "Back to round setup")

    def test_label_page_avoids_unity_sample_text_and_collapses_technical_checks(self):
        label_url = reverse("playtests:label", args=[self.draft_round.pk])
        response = self.client.get(label_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Unity sample")
        self.assertContains(response, "<details")
        self.assertContains(response, reverse("set_language"))

    def test_cloud_studio_verification_code_uses_visible_text_input(self):
        form = StudioForm()
        widget = form.fields["code"].widget
        self.assertEqual(widget.input_type, "text")
        self.assertEqual(widget.attrs.get("autocomplete"), "one-time-code")

    def test_run_page_links_to_prefilled_decision_form(self):
        self.draft_round.open()
        self.draft_round.save()
        tester = PlaytestTester.objects.create(round=self.draft_round, client_id=str(uuid.uuid4()))
        run = PlaytestRun.objects.create(
            project=self.lab,
            round=self.draft_round,
            tester=tester,
            client_id=str(uuid.uuid4()),
            expires_at=timezone.now() + timedelta(days=30),
        )
        run_url = reverse("playtests:run", args=[self.lab.pk, self.draft_round.pk, run.pk])
        run_page = self.client.get(run_url)
        self.assertEqual(run_page.status_code, 200)
        decision_link = (
            f"{reverse('playtests:review_round', args=[self.lab.pk, self.draft_round.pk])}"
            f"?decision=new&amp;evidence_run={run.pk}#lab-new-decision"
        )
        self.assertContains(run_page, decision_link)

        prefilled = self.client.get(
            reverse("playtests:review_round", args=[self.lab.pk, self.draft_round.pk]),
            {"decision": "new", "evidence_run": str(run.pk)},
        )
        self.assertEqual(prefilled.status_code, 200)
        self.assertContains(prefilled, f'value="{run.pk}"')

    @override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
    def test_editor_rounds_returns_paused_round_hint_when_none_open(self):
        raw_token = "ptl_" + "A" * 43
        PlaytestAccessToken.objects.create(
            project=self.lab,
            scope="editor",
            issued_to=self.operator,
            label="Editor",
            digest=hashlib.sha256(raw_token.encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(minutes=15),
        )
        response = self.client.get(
            reverse("playtest_api:rounds", args=[self.lab.pk]),
            HTTP_AUTHORIZATION=f"Bearer {raw_token}",
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["rounds"], [])
        self.assertEqual(body["paused_rounds"], 1)
        self.assertIn("Open a paused round", body["hint"])

    def test_new_build_shows_friendly_field_errors_for_checkpoints_and_events(self):
        url = reverse("playtests:new_build", args=[self.lab.pk])
        bad_cp = self.client.post(
            url,
            {
                "label": "0.2.0",
                "checkpoints": "Nivel 1\nintro",
                "events-TOTAL_FORMS": "1",
                "events-INITIAL_FORMS": "0",
            },
        )
        self.assertContains(bad_cp, "Invalid checkpoint")
        self.assertNotContains(bad_cp, "definition_invalid at checkpoints")

        bad_bounds = self.client.post(
            url,
            {
                "label": "0.2.0",
                "checkpoints": "intro\nfinish",
                "events-TOTAL_FORMS": "1",
                "events-INITIAL_FORMS": "0",
                "events-0-event": "boss_fight",
                "events-0-field": "attempts",
                "events-0-kind": "integer",
                "events-0-minimum": "10",
                "events-0-maximum": "2",
            },
        )
        self.assertContains(bad_bounds, "Maximum must be greater than or equal to minimum.")

    def test_new_game_form_places_primary_submit_before_tutorial_button(self):
        response = self.client.get(reverse("playtests:new_game"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertLess(html.index("Create game and configure build"), html.index('name="tutorial"'))

    @override_settings(
        PLAYTESTS_CLOUD_ENABLED=True,
        PLAYTESTS_LOCAL_ONLY=False,
        PUBLIC_BASE_URL="https://playtests.example.invalid",
        PLAYTESTS_OPERATOR_CONTACT="mailto:playtests@example.invalid",
        MAINTENANCE_MAX_AGE_MINUTES=1500,
    )
    def test_cloud_password_reset_and_expired_signup_notice(self):
        self.client.logout()
        reset_page = self.client.get(reverse("password_reset"), secure=True)
        self.assertEqual(reset_page.status_code, 200)
        self.assertContains(reset_page, "Reset password")
        login_page = self.client.get(reverse("login"), secure=True)
        self.assertContains(login_page, reverse("password_reset"))

        session = self.client.session
        session["playtests_signup"] = {
            "email": "dev@example.invalid",
            "digest": "expired",
            "expires": timezone.now().timestamp() - 5,
        }
        session.save()
        expired_redirect = self.client.get(reverse("cloud:verify"), secure=True)
        self.assertEqual(expired_redirect.status_code, 302)
        self.assertEqual(expired_redirect.url, reverse("cloud:signup") + "?expired=1")
        expired = self.client.get(expired_redirect.url, secure=True)
        self.assertContains(expired, "verification code expired after 10 minutes")

    def test_standard_round_filters_and_error_templates(self):
        form = RoundFilterForm(adapter="standard-1")
        self.assertIn("outcome", form.fields)
        self.assertIn("coverage", form.fields)
        for name in ("400.html", "403.html", "404.html", "500.html"):
            rendered = render_to_string(name)
            self.assertIn("Playtest Lab", rendered)

    @override_settings(PLAYTESTS_OPERATOR_CONTACT="mailto:playtests@example.invalid")
    def test_cleanup_expired_archives_removes_old_closed_zips_only(self):
        old_round = PlaytestRound.objects.create(
            build=self.build,
            label="Old closed",
            question="Done?",
            is_test=False,
            collection_paused=True,
            opened_at=timezone.now() - timedelta(days=42),
            closed_at=timezone.now() - timedelta(days=40),
            closes_at=timezone.now() - timedelta(days=35),
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / str(self.lab.pk)
            root.mkdir(parents=True)
            old_zip = root / f"{old_round.pk}.zip"
            live_zip = root / f"{self.draft_round.pk}.zip"
            old_zip.write_bytes(b"PK\x03\x04old")
            live_zip.write_bytes(b"PK\x03\x04live")
            with override_settings(PLAYTESTS_BUILD_ROOT=tmp, PLAYTESTS_LOCAL_ONLY=False):
                removed = cleanup_expired_archives(grace_days=30)
            self.assertEqual(removed, 1)
            self.assertFalse(old_zip.exists())
            self.assertTrue(live_zip.exists())
