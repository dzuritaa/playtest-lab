"""Full panel-to-editor and private download boundaries, with no external services."""

from datetime import timedelta
from io import BytesIO
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from playtest_lab.definitions import DEFAULT_DEFINITION

from .collection import clear_retention_cache
from .configuration import create_build, create_game, create_round, set_collection
from .models import PlaytestAccessToken, PlaytestInvitation, PlaytestRun
from .tests import healthy_purge


@override_settings(
    PLAYTESTS_COLLECTION_ENABLED=True,
    PUBLIC_BASE_URL="https://testserver",
    PLAYTESTS_OPERATOR_CONTACT="mailto:privacy@example.invalid",
)
class ExternalTests(TestCase):
    def setUp(self):
        healthy_purge()
        self.addCleanup(clear_retention_cache)
        self.lab = create_game("Sky", studio_name="Upper")
        self.build = create_build(self.lab, DEFAULT_DEFINITION, label="A", source_revision="a")
        owner = get_user_model().objects.create_user("owner")
        self.member = self.lab.memberships.create(user=owner, role="maintainer")
        self.client.force_login(owner)
        self.pair = reverse("playtests:pair", args=[self.lab.pk])
        self.rounds = reverse("playtest_api:rounds", args=[self.lab.pk])

    def opened(self, build=None, **kwargs):
        return set_collection(
            create_round(
                build or self.build,
                label="Check",
                question="Done?",
                closes_at=timezone.now() + timedelta(days=2),
                **kwargs,
            ),
            "open",
        )

    def headers(self):
        response = self.client.post(self.pair, {"action": "pair"})
        self.assertContains(response, "https://testserver")
        secret = response.context["secret"]
        self.assertNotContains(self.client.get(self.pair), secret)
        self.assertNotIn(secret, PlaytestAccessToken.objects.get().digest)
        return {"HTTP_AUTHORIZATION": "Bearer " + secret}

    def test_rotation_disconnect_and_loss_of_role(self):
        old = self.headers()
        current = self.headers()
        other = create_game("Ice", studio_name="Glacier")
        self.assertEqual(self.client.get(self.rounds, **old).status_code, 401)
        self.assertEqual(self.client.get(reverse("playtest_api:rounds", args=[other.pk]), **current).status_code, 403)
        self.assertEqual(self.client.get(self.rounds, **current).status_code, 200)
        self.client.post(self.pair, {"action": "disconnect"})
        self.assertEqual(self.client.get(self.rounds, **current).status_code, 401)
        active = self.headers()
        self.member.role = "reader"
        self.member.save()
        self.assertEqual(self.client.get(self.rounds, **active).status_code, 403)
        self.assertEqual(self.client.post(self.pair, {"action": "pair"}).status_code, 403)

    def test_probe_uses_one_synthetic_identity_and_cannot_access_reports_or_human_data(self):
        test = self.opened(participant_limit=1)
        players = self.opened(is_test=False)
        headers = self.headers()

        def url(name, r):
            return reverse("playtest_api:" + name, args=[self.lab.pk, r.pk])

        self.assertEqual(len(self.client.get(self.rounds, **headers).json()["rounds"]), 2)
        config = self.client.get(url("config", players), **headers).json()["configuration"]
        self.assertEqual(config["label_status"], "final")
        for name in ("report", "status"):
            self.assertEqual(self.client.get(url(name, test), **headers).status_code, 403)
        action = reverse("playtest_api:collection", args=[self.lab.pk, players.pk, "pause"])
        self.assertEqual(self.client.post(action, **headers).status_code, 403)
        self.assertEqual(self.client.post(url("probe", players), {"is_test": "true"}, **headers).status_code, 403)
        for _ in range(2):
            response = self.client.post(url("probe", test), **headers)
            self.assertEqual(response.json().get("accepted_events"), 5, response.content)
        self.assertEqual((test.testers.count(), test.runs.count(), PlaytestRun.objects.count()), (1, 2, 2))
        set_collection(test, "pause")
        self.assertEqual(self.client.post(url("probe", test), **headers).status_code, 409)

    @override_settings(PLAYTESTS_ALLOWED_ORIGINS=["https://game.example.invalid"])
    def test_editor_cannot_bypass_required_browser_origin_or_expiry(self):
        browser = self.opened(browser_origin="https://game.example.invalid", require_browser_origin=True)
        headers = self.headers()
        self.assertFalse(self.client.get(self.rounds, **headers).json()["rounds"][0]["accepts_collection"])
        url = reverse("playtest_api:probe", args=[self.lab.pk, browser.pk])
        self.assertEqual(self.client.post(url, **headers).json()["error"]["code"], "browser_required")
        self.assertFalse(PlaytestRun.objects.exists())
        PlaytestAccessToken.objects.update(expires_at=timezone.now())
        self.assertEqual(self.client.get(self.rounds, **headers).status_code, 401)

    def test_goal_guides_build_round_and_player_setup(self):
        url = reverse("playtests:new_build", args=[self.lab.pk]) + "?goal=time"
        form = self.client.get(url).context["form"]
        self.assertEqual(form["checkpoints"].value(), "section_enter\nsection_exit")
        response = self.client.post(
            url,
            {
                "label": "Timed",
                "checkpoints": form["checkpoints"].value(),
                "events-TOTAL_FORMS": 0,
                "events-INITIAL_FORMS": 0,
            },
        )
        build = self.lab.builds.get(label="Timed")
        self.assertEqual(build.source_revision, "Timed")
        page = self.client.get(response.url)
        self.assertEqual(page.context["form"]["question"].value(), "How long does this section take?")
        self.opened(build)
        player_page = self.client.get(response.url + "&players=1")
        self.assertTrue(player_page.context["form"]["human_playtest"].value())

    def test_comparison_rejects_foreign_builds_and_mixed_round_types(self):
        test = self.opened()
        other_build = create_build(self.lab, DEFAULT_DEFINITION, label="B", source_revision="b")
        other = self.opened(other_build)
        report = reverse("playtests:review_round", args=[self.lab.pk, test.pk])
        self.assertEqual(self.client.get(report).context["summary"]["runs"], 0)
        self.client.post(reverse("playtest_api:probe", args=[self.lab.pk, test.pk]), **self.headers())
        self.assertEqual(self.client.get(report).context["summary"]["runs"], 1)
        url = reverse("playtests:compare", args=[self.lab.pk, test.pk])
        response = self.client.get(url, {"other": other.pk})
        self.assertContains(response, "1 / 1 (100%)")
        self.assertEqual(response.context["common"][0], ("intro", 1, 0))
        foreign = create_game("Ice", studio_name="Glacier")
        third = create_build(foreign, DEFAULT_DEFINITION, label="C", source_revision="c")
        for bad in (self.opened(third), self.opened(other_build, is_test=False), test):
            self.assertEqual(self.client.get(url, {"other": bad.pk}).status_code, 400)

    def test_private_archive_requires_approval_revocation_and_safe_paths(self):
        players = self.opened(is_test=False)
        args = [self.lab.pk, players.pk]
        url = reverse("playtests:distribution", args=args)
        invite = reverse("invitations:manage", args=args)

        def archive(entry):
            buffer = BytesIO()
            with ZipFile(buffer, "w") as file:
                file.writestr(entry, b"safe test")
            return SimpleUploadedFile("demo.zip", buffer.getvalue())

        with TemporaryDirectory() as root, self.settings(PLAYTESTS_BUILD_ROOT=root):
            self.assertContains(self.client.post(url, {"archive": archive("ok")}), "ask the operator")
            self.lab.allow_build_hosting = True
            self.lab.save()
            for entry in ("../bad", "C:/bad", "bad\\file"):
                self.assertContains(self.client.post(url, {"archive": archive(entry)}), "Choose a valid ZIP")
            upload = archive("game/data")
            expected = upload.read()
            upload.seek(0)
            self.assertRedirects(self.client.post(url, {"archive": upload}), invite)
            self.assertContains(self.client.post(url, {"archive": archive("new")}), "Remove the existing archive")
            response = self.client.post(
                invite, {"action": "publish", "minutes": 5, "goal": "Play", "instructions": "Run", "hosted": "on"}
            )
            self.assertRedirects(response, invite)
            self.assertContains(self.client.get(invite), url)
            link = reverse("invitations:download", args=[PlaytestInvitation.objects.get().token])
            guest = Client()
            download = guest.get(link)
            self.assertIn("attachment", download["Content-Disposition"])
            self.assertIn("sandbox", download["Content-Security-Policy"])
            self.assertEqual(b"".join(download.streaming_content), expected)
            self.assertContains(self.client.post(url, {"action": "remove"}), "Revoke the active download")
            self.client.post(invite, {"action": "revoke"})
            self.assertEqual(guest.get(link).status_code, 404)
            self.assertRedirects(self.client.post(url, {"action": "remove"}), url)
            self.assertFalse(self.client.get(url).context["stored"])
