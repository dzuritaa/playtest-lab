from datetime import timedelta
from struct import pack
from unittest.mock import patch
import zlib

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import Client, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from playtest_lab.definitions import DEFAULT_DEFINITION

from ..configuration import create_build, create_round, set_collection
from ..models import PlaytestComment, PlaytestMembership, PlaytestRound, PlaytestTester
from ..tests import ProjectFixture
from .covers import MAX_BYTES, SIGNATURE, _chunk, clean_cover
from .models import PlaytestInvitation

FEEDBACK = {"consent": "yes", "enjoyment": "4", "obstacle": "controls"}
PUBLISH = {
    "action": "publish",
    "goal": "Get to the boat",
    "minutes": "10",
    "instructions": "Use the arrow keys.\nFind the island.",
    "external_url": "https://games.itch.io/example",
}


def png(*, width=1, color=2, interlace=0, data=zlib.compress(b"\x00\x80\x80\x80")):
    return (
        SIGNATURE
        + _chunk(b"IHDR", pack(">IIBBBBB", width, 1, 8, color, 0, 0, interlace))
        + _chunk(b"tEXt", b"private")
        + _chunk(b"IDAT", data)
        + _chunk(b"IEND", b"")
    )


def indexed_png(*, width=1, palette=b"\x10\x20\x30\x40\x50\x60", trns=b"", data=zlib.compress(b"\x00\x00")):
    chunks = [SIGNATURE, _chunk(b"IHDR", pack(">IIBBBBB", width, 1, 8, 3, 0, 0, 0))]
    if palette is not None:
        chunks.append(_chunk(b"PLTE", palette))
    if trns:
        chunks.append(_chunk(b"tRNS", trns))
    chunks.extend([_chunk(b"tEXt", b"private"), _chunk(b"IDAT", data), _chunk(b"IEND", b"")])
    return b"".join(chunks)


class CoverTests(SimpleTestCase):
    def test_accepts_indexed_png_and_strips_ancillary_chunks(self):
        cleaned = clean_cover(SimpleUploadedFile("cover.png", indexed_png(trns=b"\xff\x80")))
        self.assertIn(b"PLTE", cleaned)
        self.assertIn(b"tRNS", cleaned)
        self.assertNotIn(b"tEXt", cleaned)

    def test_rejects_unsupported_malformed_and_oversized_images(self):
        for invalid in (
            b"<svg/>",
            png(width=1921),
            png(color=0),
            png(color=3),
            indexed_png(palette=b"\x10\x20"),
            indexed_png(trns=b"\xff\x80\x00"),
            png(interlace=1),
            png(data=b"errors"),
            png(data=zlib.compress(bytes(100000))),
            png()[:-3],
            png() + b"trailing data",
            png().replace(b"private", b"changed"),
            png().replace(b"IDAT", b"XXXX"),
            b"z" * (MAX_BYTES + 1),
        ):
            with self.subTest(size=len(invalid)), self.assertRaises(ValidationError):
                clean_cover(SimpleUploadedFile("cover.png", invalid))


@override_settings(
    PLAYTESTS_COLLECTION_ENABLED=True,
    PUBLIC_BASE_URL="https://playtests.example.invalid",
    PLAYTESTS_OPERATOR_CONTACT="mailto:playtests@example.invalid",
)
class InvitationTests(ProjectFixture):
    def setUp(self):
        self.build = create_build(self.lab, DEFAULT_DEFINITION, label="Internal build", source_revision="private")
        self.round = create_round(
            self.build,
            label="Internal round",
            question="Private question",
            is_test=False,
            closes_at=timezone.now() + timedelta(days=2),
            collection_paused=False,
        )
        self.round.open()
        self.manage = reverse("invitations:manage", args=[self.lab.pk, self.round.pk])
        PlaytestMembership.objects.create(project=self.lab, user=self.owner, role="maintainer")
        self.client.force_login(self.owner)
        self.player = Client()

    def publish(self, **changes):
        response = self.client.post(self.manage, {**PUBLISH, **changes})
        self.assertRedirects(response, self.manage)
        self.invite = PlaytestInvitation.objects.get(round=self.round)
        self.url = reverse("invitations:play", args=[self.invite.token])
        self.download = reverse("invitations:download", args=[self.invite.token])
        self.cover = reverse("invitations:cover", args=[self.invite.token])

    def test_private_permissions_and_cross_project_scope(self):
        response = self.player.get(self.manage)
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(str(self.round.pk), response["Location"])
        self.assertEqual(response["Cache-Control"], "private, no-store")
        for user, code in ((self.reader, 403), (self.reviewer, 403), (self.stranger, 404)):
            self.client.force_login(user)
            self.assertEqual(self.client.post(self.manage, PUBLISH).status_code, code)
        self.client.force_login(self.operator)
        other = reverse("invitations:manage", args=[self.other_lab.pk, self.round.pk])
        self.assertEqual(self.client.get(other).status_code, 404)
        self.assertContains(self.client.get(self.manage), "Create invitation link")
        self.assertFalse(PlaytestInvitation.objects.exists())

    def test_requires_open_collecting_human_round_and_valid_origin(self):
        draft = create_round(self.build, label="Draft", question="Question", is_test=False)
        draft_url = reverse("invitations:manage", args=[self.lab.pk, draft.pk])
        self.assertEqual(self.client.post(draft_url, PUBLISH).status_code, 400)
        synthetic = create_round(self.build, label="Synthetic", question="Question")
        test_url = reverse("invitations:manage", args=[self.lab.pk, synthetic.pk])
        self.assertEqual(self.client.post(test_url, PUBLISH).status_code, 404)
        PlaytestRound.objects.filter(pk=self.round.pk).update(browser_origin="https://web.example.invalid")
        self.assertEqual(self.client.post(self.manage, PUBLISH).status_code, 400)
        with self.settings(PLAYTESTS_ALLOWED_ORIGINS=["https://web.example.invalid"]):
            self.publish()
            self.assertEqual(self.player.get(self.url).status_code, 200)
        self.assertEqual(self.player.get(self.url).status_code, 404)

    def test_validation_and_safe_content(self):
        for change in (
            {"external_url": "http://untrusted.example/"},
            {"external_url": "https://user:password@untrusted.example/"},
            {"external_url": "javascript:alert(1)"},
            {"external_url": "", "hosted": "on"},
            {"minutes": "241"},
            {"instructions": "hidden\u2069text"},
            {"artwork": SimpleUploadedFile("cover.png", b"wrong")},
        ):
            with self.subTest(fields=list(change)):
                response = self.client.post(self.manage, {**PUBLISH, **change})
                self.assertTrue(response.context["form"].errors)
        self.assertFalse(PlaytestInvitation.objects.exists())
        self.publish(goal="<script>evil()</script>")
        self.assertContains(self.player.get(self.url), "&lt;script&gt;evil()&lt;/script&gt;")

    def test_player_view_exposes_only_public_content(self):
        self.publish(artwork=SimpleUploadedFile("cover.png", png()))
        self.assertContains(self.client.get(self.manage), "https://playtests.example.invalid" + self.url)
        response = self.player.get(self.url)
        self.assertContains(response, "Game A")
        self.assertContains(response, PUBLISH["goal"])
        self.assertContains(response, PUBLISH["external_url"])
        self.assertContains(response, reverse("playtests:label", args=[self.round.pk]))
        self.assertContains(response, 'rel="noopener noreferrer external"')
        self.assertContains(response, 'value="yes"')
        self.assertNotContains(response, "<script")
        self.assertNotContains(response, "Private question")
        self.assertNotContains(response, "Internal round")
        self.assertNotContains(response, str(self.round.collection_id))
        self.assertNotContains(response, str(self.lab.pk))
        self.assertNotIn(str(self.round.pk), self.url)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response["Referrer-Policy"], "no-referrer")
        self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")
        self.assertIn("default-src 'self'", response["Content-Security-Policy"])
        spanish = self.player.get(self.url, HTTP_ACCEPT_LANGUAGE="es")
        self.assertContains(spanish, '<html lang="es">')
        self.assertContains(spanish, "Aproximadamente 10 minutos")
        self.assertContains(self.client.get(self.manage, HTTP_ACCEPT_LANGUAGE="es"), "Copiar enlace de invitación")
        image = self.player.get(self.cover)
        self.assertEqual(image["Content-Type"], "image/png")
        self.assertIn("sandbox", image["Content-Security-Policy"])
        self.assertNotIn(b"private", image.content)
        self.assertIn(b"IDAT", image.content)
        self.assertEqual(self.player.post(self.cover, {}).status_code, 405)

    def test_revoke_replace_and_expire(self):
        self.publish(artwork=SimpleUploadedFile("cover.png", png()))
        old = self.url
        self.assertEqual(self.client.post(self.manage, PUBLISH).status_code, 400)
        self.assertEqual(self.player.post(old, FEEDBACK).status_code, 302)
        self.client.post(self.manage, {"action": "revoke"})
        self.invite.refresh_from_db()
        self.assertFalse(self.invite.cover)
        self.assertIsNone(self.invite.token)
        self.assertRedirects(self.client.post(self.manage, {"action": "revoke"}), self.manage)
        for route in (self.cover, old, "/jugar/no-such-key/", old[:-1] + "x/"):
            self.assertEqual(self.player.get(route).status_code, 404)
        self.assertEqual(self.player.post(old, FEEDBACK).status_code, 404)
        self.publish()
        self.assertNotEqual(old, self.url)
        self.assertEqual(self.invite.response_count, 1)
        self.assertEqual(self.player.get(old).status_code, 404)
        self.assertEqual(self.player.get(self.cover).status_code, 404)
        self.round.close()
        self.assertTrue(self.round.accepts_collection)
        self.assertEqual(self.player.get(self.url).status_code, 404)
        self.assertContains(self.client.get(self.manage), "1 response")

    def test_global_project_and_round_gates(self):
        self.publish()
        for settings in (
            {"PLAYTESTS_LOCAL_ONLY": True},
            {"PLAYTESTS_COLLECTION_ENABLED": False},
            {"PUBLIC_BASE_URL": "http://unsafe.invalid"},
        ):
            with self.settings(**settings):
                self.assertEqual(self.player.get(self.url).status_code, 404)
        self.lab.is_enabled = False
        self.lab.save()
        self.assertEqual(self.player.get(self.url).status_code, 404)
        self.lab.is_enabled = True
        self.lab.save()
        set_collection(self.round, "pause")
        self.assertEqual(self.player.post(self.url, FEEDBACK).status_code, 404)
        set_collection(self.round, "open")
        self.assertEqual(self.player.get(self.url).status_code, 200)
        self.round.revoke()
        self.assertEqual(self.player.get(self.url).status_code, 404)
        self.assertRedirects(self.client.post(self.manage, {"action": "revoke"}), self.manage)

    def test_explicit_hosting_only_and_download_checks(self):
        self.publish()
        with patch("apps.playtests.distribution.has_download", return_value=True):
            self.assertEqual(self.player.get(self.download).status_code, 404)
            self.assertContains(self.player.get(self.url), PUBLISH["external_url"])
            self.client.post(self.manage, {"action": "revoke"})
            self.assertTrue(self.client.post(self.manage, {**PUBLISH, "hosted": "on"}).context["form"].errors)
            self.publish(external_url="", hosted="on")
            self.assertContains(self.player.get(self.url), self.download)
            with patch("apps.playtests.distribution.download", return_value=HttpResponse(b"test")):
                self.assertEqual(self.player.get(self.download).content, b"test")
        self.assertEqual(self.player.get(self.download).status_code, 404)
        self.assertEqual(self.player.get(self.url).status_code, 404)
        self.client.post(self.manage, {"action": "revoke"})
        self.publish()
        self.assertFalse(self.invite.hosted)

    def test_csrf_consent_fixed_answers_and_separate_totals(self):
        self.publish()
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(browser.post(self.url, FEEDBACK).status_code, 403)
        browser.get(self.url)
        data = {**FEEDBACK, "csrfmiddlewaretoken": browser.cookies["csrftoken"].value}
        for invalid in ({"consent": ""}, {"consent": "no"}, {"obstacle": "email@example.org"}, {"enjoyment": "6"}):
            response = browser.post(self.url, {**data, **invalid})
            self.assertTrue(response.context["form"].errors)
        self.invite.refresh_from_db()
        self.assertEqual(self.invite.totals, {})
        response = browser.post(self.url, {**data, "comment": "ignored"}, follow=True)
        self.assertContains(response, "Thanks!")
        self.assertEqual(browser.cookies["survey_done"]["path"], self.url)
        self.assertContains(browser.post(self.url, data), "Thanks!")
        self.invite.refresh_from_db()
        self.assertEqual(self.invite.totals, {"obstacle": {"controls": 1}, "enjoyment": {"4": 1}})
        self.assertFalse(PlaytestTester.objects.exists())
        self.assertFalse(PlaytestComment.objects.exists())
        self.assertNotContains(self.player.get(self.url), "1 response")
        self.client.force_login(self.reader)
        detail = self.client.get(reverse("playtests:review_round", args=[self.lab.pk, self.round.pk]))
        self.assertContains(detail, "1 response")
        self.assertIn("cover", detail.context["round"].invitation.get_deferred_fields())
        self.assertNotContains(detail, self.url)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(self.manage), "1 response")

    def test_minute_and_total_response_limits(self):
        self.publish()
        with patch("apps.playtests.invitations.views.SURVEYS_PER_MINUTE", 1):
            self.player.post(self.url, FEEDBACK)
            limited = Client().post(self.url, FEEDBACK)
            self.assertEqual(limited.status_code, 429)
            self.assertIn("Retry-After", limited)
        with patch("apps.playtests.invitations.views.MAX_SURVEYS", 1):
            self.assertContains(Client().get(self.url), "response limit")
            self.assertEqual(Client().post(self.url, FEEDBACK).status_code, 429)
        self.invite.refresh_from_db()
        self.assertEqual(self.invite.response_count, 1)
