"""Cloud signup and participant caps use local, disposable data only."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
import json
import os
import re
import runpy
import sys
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management import call_command
from django.db import close_old_connections, connection, connections
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from playtest_lab.definitions import DEFAULT_DEFINITION

from .cloud.policy import create_owned_game, participant_limit
from .collection import clear_retention_cache
from .configuration import apply_manifest, create_build, create_game, create_round
from .errors import IngestionError
from .ingestion import receive_batch
from .models import CloudStudio, PlaytestBudget, PlaytestMembership, PlaytestProject, PlaytestRound
from .test_ingestion_concurrency import tester_body
from .test_platform import STRONG_TEST_KEY
from .test_remote import credential, spec
from .tests import healthy_purge

User = get_user_model()
CLOUD = {
    "PLAYTESTS_CLOUD_ENABLED": True,
    "PLAYTESTS_COLLECTION_ENABLED": True,
    "PLAYTESTS_OPERATOR_CONTACT": "mailto:deletion@example.invalid",
    "PUBLIC_BASE_URL": "https://testserver",
}


class CloudConfigTests(SimpleTestCase):
    def test_registration_requires_secure_server_contact_retention_and_transport(self):
        env = {
            "DJANGO_ENV": "production",
            "DJANGO_SECRET_KEY": STRONG_TEST_KEY,
            "DJANGO_ALLOWED_HOSTS": "lab.example.com",
            "PUBLIC_BASE_URL": "https://lab.example.com",
            "PLAYTESTS_OPERATOR_CONTACT": CLOUD["PLAYTESTS_OPERATOR_CONTACT"],
            "PLAYTESTS_CLOUD_ENABLED": "true",
            "EMAIL_HOST": "smtp.example.com",
            "DEFAULT_FROM_EMAIL": "lab@example.com",
        }
        path = settings.BASE_DIR / "config" / "settings.py"
        with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", ["manage.py", "check"]):
            self.assertTrue(runpy.run_path(str(path))["PLAYTESTS_CLOUD_ENABLED"])
            for key, value in (
                ("PUBLIC_BASE_URL", "http://lab.example.com"),
                ("DJANGO_SESSION_COOKIE_SECURE", "false"),
                ("PLAYTESTS_OPERATOR_CONTACT", ""),
                ("MAINTENANCE_MAX_AGE_MINUTES", "0"),
                ("PLAYTESTS_CLOUD_MAX_PARTICIPANTS", "0"),
                ("DEFAULT_FROM_EMAIL", ""),
                ("EMAIL_USE_TLS", "false"),
            ):
                with (
                    self.subTest(key=key),
                    patch.dict(os.environ, {key: value}),
                    self.assertRaises(ImproperlyConfigured),
                ):
                    runpy.run_path(str(path))


@override_settings(**CLOUD, PLAYTESTS_CLOUD_MAX_PROJECTS=2)
class RegistrationTests(TestCase):
    email = "studio+friends@example.invalid"
    data = {
        "password1": "Pine&Rock-9826",
        "password2": "Pine&Rock-9826",
        "studio_name": "Northern",
        "title": "Fjord",
    }

    def send_code(self):
        response = self.client.post(reverse("cloud:signup"), {"email": self.email.upper()}, secure=True)
        self.assertRedirects(response, reverse("cloud:verify"), fetch_redirect_response=False)
        self.assertEqual(mail.outbox[-1].to, [self.email])
        return re.findall(r"\b[0-9a-f]{16}\b", mail.outbox[-1].body)[0]

    def verify(self, code):
        return self.client.post(reverse("cloud:verify"), {**self.data, "code": code}, secure=True)

    def test_opt_in_and_secure_transport_required(self):
        url = reverse("cloud:signup")
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(Client(enforce_csrf_checks=True).post(url, secure=True).status_code, 403)
        for config in (
            {"PLAYTESTS_CLOUD_ENABLED": False},
            {"PLAYTESTS_LOCAL_ONLY": True},
            {"PLAYTESTS_OPERATOR_CONTACT": None},
            {"PUBLIC_BASE_URL": "http://localhost"},
            {"MAINTENANCE_MAX_AGE_MINUTES": 0},
        ):
            with self.subTest(config=config), self.settings(**config):
                self.assertEqual(self.client.get(url, secure=True).status_code, 404)
                self.assertEqual(self.client.get(reverse("cloud:verify"), secure=True).status_code, 404)
        self.assertEqual(len(mail.outbox), 0)

    def test_verified_studio_starts_in_its_own_game_then_can_only_create_there(self):
        other = create_game("Unrelated", studio_name="Another")
        self.assertContains(self.client.get(reverse("login"), secure=True), reverse("cloud:signup"))
        self.assertContains(self.client.get(reverse("cloud:signup"), secure=True), "Send verification code")
        code = self.send_code()
        self.assertContains(self.client.get(reverse("cloud:verify"), secure=True), self.email)
        self.assertContains(self.verify("wrong"), "Invalid verification")
        self.assertFalse(User.objects.exists())
        response = self.verify(code)
        owner = User.objects.get()
        self.assertFalse(owner.is_staff or owner.is_superuser)
        self.assertEqual(owner.username, self.email)
        lab = PlaytestProject.objects.visible_to(owner).get()
        self.assertEqual(CloudStudio.objects.get(owner=owner).studio, lab.project.studio)
        self.assertEqual(lab.memberships.get().role, "maintainer")
        self.assertRedirects(response, reverse("playtests:new_build", args=[lab.pk]), fetch_redirect_response=False)
        self.assertEqual(
            self.client.get(reverse("playtests:review_project", args=[other.pk]), secure=True).status_code, 404
        )
        self.client.logout()
        response = self.client.post(
            reverse("login"), {"username": self.email, "password": self.data["password1"]}, secure=True
        )
        self.assertRedirects(response, reverse("playtests:index"), fetch_redirect_response=False)
        home = self.client.get(reverse("playtests:index"), secure=True)
        self.assertContains(home, "Project usage")
        self.assertNotContains(home, "Unrelated")
        new = reverse("playtests:new_game")
        self.assertNotContains(self.client.get(new, secure=True), "Another")
        self.assertEqual(
            self.client.post(new, {"title": "Lake", "studio": other.project.studio_id}, secure=True).status_code, 302
        )
        self.assertEqual(lab.project.studio.projects.count(), 2)
        self.assertContains(self.client.post(new, {"title": "Sky"}, secure=True), "game limit")
        lab.memberships.update(is_active=False)
        self.assertEqual(self.client.get(reverse("playtests:new_build", args=[lab.pk]), secure=True).status_code, 404)

    def test_existing_account_and_expired_code_cannot_provision(self):
        User.objects.create_user("taken", email=self.email)
        code = self.send_code()
        self.assertContains(self.verify(code), "already has an account")
        with patch("apps.playtests.cloud.views.timezone.now", return_value=timezone.now() + timedelta(minutes=11)):
            self.assertRedirects(self.verify(code), reverse("cloud:signup"), fetch_redirect_response=False)
        self.assertFalse(CloudStudio.objects.exists())

    def test_rate_and_transport_failures(self):
        self.send_code()
        request = self.client.post(reverse("cloud:signup"), {"email": self.email}, secure=True)
        self.assertEqual((request.status_code, len(mail.outbox)), (429, 1))
        for _ in range(5):
            self.verify("bad")
        self.assertEqual(self.verify("bad").status_code, 429)
        with patch("apps.playtests.cloud.views.send_mail", side_effect=OSError):
            self.assertEqual(
                self.client.post(reverse("cloud:signup"), {"email": "new@example.invalid"}, secure=True).status_code,
                503,
            )
        self.assertFalse(User.objects.exists())


@override_settings(**CLOUD)
class CloudMaintenanceTests(TransactionTestCase):
    def test_maintenance_only_removes_bounded_batches_of_expired_sessions(self):
        now = timezone.now()
        Session.objects.bulk_create(
            [Session(session_key=f"expired-{i}", expire_date=now - timedelta(days=1)) for i in range(2001)]
        )
        Session.objects.create(session_key="current", expire_date=now + timedelta(hours=1))
        with self.settings(PLAYTESTS_CLOUD_ENABLED=False):
            call_command("playtest_maintenance", stdout=StringIO())
        self.assertEqual(Session.objects.count(), 2002)
        call_command("playtest_maintenance", stdout=StringIO())
        self.assertEqual(Session.objects.count(), 2)
        call_command("playtest_maintenance", stdout=StringIO())
        self.assertEqual(Session.objects.get().pk, "current")


def setup_round(owner):
    lab = create_owned_game(owner, "Fjord", studio_name="Northern")
    build = create_build(lab, DEFAULT_DEFINITION, label="First", source_revision="A")
    round_ = create_round(
        build, label="Invite", is_test=False, question="Where?", closes_at=timezone.now() + timedelta(days=1)
    )
    return lab, round_


def batch(round_):
    body = json.loads((settings.BASE_DIR / "contracts/playtests/standard-1/batch.json").read_text())
    body.update(collection_id=str(round_.collection_id), round_id=str(round_.pk), build_id=str(round_.build_id))
    return body


@override_settings(**CLOUD, PLAYTESTS_CLOUD_MAX_PARTICIPANTS=3)
class HumanRoundTests(TestCase):
    def setUp(self):
        healthy_purge()
        self.addCleanup(clear_retention_cache)
        self.owner = User.objects.create_user("Northern")
        self.client.force_login(self.owner)
        self.lab, self.round = setup_round(self.owner)
        self.url = reverse("playtests:connect", args=[self.lab.pk, self.round.pk])

    def test_confirm_current_label_on_open_and_resume_and_require_fresh_retention(self):
        page = self.client.get(self.url, secure=True)
        self.assertContains(page, 'name="confirmed_label"')
        label = page.context["round_label_sha256"]
        self.assertContains(
            self.client.post(self.url, {"action": "open"}, secure=True), "Review the current data label"
        )
        data = {"action": "open", "confirmed_label": label}
        with self.settings(PLAYTESTS_OPERATOR_CONTACT="mailto:other@example.invalid"):
            self.assertContains(self.client.post(self.url, data, secure=True), "Review the current data label")
        with patch("apps.playtests.configuration.retention_blocked", return_value=True):
            self.assertContains(self.client.post(self.url, data, secure=True), "retention maintenance are required")
        self.round.refresh_from_db()
        self.assertIsNone(self.round.opened_at)
        self.assertEqual(self.client.post(self.url, data, secure=True).status_code, 302)
        self.round.refresh_from_db()
        self.assertEqual(self.round.label_sha256, label)
        self.assertEqual(self.client.post(self.url, {"action": "pause"}, secure=True).status_code, 302)
        self.assertEqual(self.client.post(self.url, {"action": "open"}, secure=True).status_code, 200)
        self.round.refresh_from_db()
        self.assertTrue(self.round.collection_paused)
        self.assertEqual(self.client.post(self.url, data, secure=True).status_code, 302)
        self.lab.memberships.update(role=PlaytestMembership.Role.REVIEWER)
        self.assertEqual(self.client.post(self.url, data, secure=True).status_code, 403)

    def test_ordinary_projects_and_tokens_do_not_gain_human_open(self):
        secret, _ = credential(self.lab)
        api = reverse("playtest_api:collection", args=[self.lab.pk, self.round.pk, "open"])
        self.assertEqual(self.client.post(api, secure=True, HTTP_AUTHORIZATION="Bearer " + secret).status_code, 403)
        with self.settings(PLAYTESTS_CLOUD_ENABLED=False):
            self.assertEqual(self.client.post(self.url, {"action": "open"}, secure=True).status_code, 403)
        CloudStudio.objects.all().delete()
        self.assertEqual(self.client.post(self.url, {"action": "open"}, secure=True).status_code, 403)

    def test_panel_limits_and_manifest_defaults(self):
        url = reverse("playtests:new_round", args=[self.lab.pk, self.round.build_id])
        data = {"label": "Fresh", "question": "Ready?", "days": 1, "participant_limit": 4}
        self.assertContains(self.client.post(url, data, secure=True), "less than or equal to 3")
        self.assertEqual(self.client.post(url, {**data, "participant_limit": 2}, secure=True).status_code, 302)
        self.assertEqual(PlaytestRound.objects.get(label="Fresh").participant_limit, 2)
        document = spec(self.lab.pk)
        apply_manifest(self.lab, document)
        from_api = PlaytestRound.objects.get(pk=document["round"]["id"])
        self.assertEqual(from_api.participant_limit, 3)
        with self.settings(PLAYTESTS_CLOUD_ENABLED=False):
            self.assertEqual(participant_limit(from_api), 3)
        with self.settings(PLAYTESTS_CLOUD_MAX_PARTICIPANTS=1):
            self.assertEqual(participant_limit(from_api), 1)

    def test_limit_counts_testers_and_rolls_back_every_charge_on_rejection(self):
        self.round.participant_limit = 1
        self.round.collection_paused = False
        self.round.save()
        self.round.open()
        body = batch(self.round)
        self.assertTrue(receive_batch(body).created)
        self.assertFalse(receive_batch(body).created)
        self.assertTrue(receive_batch(tester_body(body, tester=body["tester_id"])).created)
        before = PlaytestBudget.objects.values().get()
        with self.assertRaises(IngestionError) as caught:
            receive_batch(tester_body(body))
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(before, PlaytestBudget.objects.values().get())
        self.assertEqual((self.round.testers.count(), self.round.runs.count()), (1, 2))
        self.round.participant_limit = 2
        with self.assertRaises(ValidationError):
            self.round.save()


@skipUnless(connection.vendor == "postgresql", "PostgreSQL row-lock verification")
@override_settings(**CLOUD, PLAYTESTS_CLOUD_MAX_PARTICIPANTS=1)
class ParticipantRaceTests(TransactionTestCase):
    def test_last_slot_is_atomic(self):
        healthy_purge()
        self.addCleanup(clear_retention_cache)
        lab, round_ = setup_round(User.objects.create_user("Race"))
        round_.collection_paused = False
        round_.save()
        round_.open()
        barrier = Barrier(2)

        def send(body):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return receive_batch(body).created
            except IngestionError as exc:
                return exc.status
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(send, [tester_body(batch(round_)) for _ in range(2)]))
        self.assertCountEqual(results, [True, 429])
        self.assertEqual(round_.testers.count(), 1)
        self.assertEqual(PlaytestBudget.objects.get(project=lab).daily_events, len(batch(round_)["events"]))
