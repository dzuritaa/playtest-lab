from copy import deepcopy
from datetime import timedelta
import json
from unittest.mock import patch
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Permission
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.core.models import MaintenanceHeartbeat
from apps.registry.models import Project, Studio
from playtest_lab.definitions import DEFAULT_DEFINITION

from .adapters import ADAPTERS, Adapter
from .collection import clear_retention_cache
from .contract_limits import ROOT
from .models import PlaytestBuild, PlaytestMembership, PlaytestProject, PlaytestRound
from .permissions import can_review, is_operator

User = get_user_model()

TEST_DEFINITION = {
    "version": 1,
    "checkpoints": ["intro", "movement", "finish"],
    "events": [
        {
            "name": "action",
            "fields": [
                {"name": "kind", "type": "enum", "choices": ["scout", "build", "ritual"]},
                {"name": "cost", "type": "integer", "min": 0, "max": 1000},
            ],
        },
        {
            "name": "speed",
            "fields": [
                {"name": "step", "type": "integer", "min": 0, "max": 10},
            ],
        },
    ],
}

_BASE_TESTER_ID = "00000000-0000-4000-8000-000000000004"
_BASE_RUN_ID = "00000000-0000-4000-8000-00000000000b"
_BASE_SESSION_1 = "00000000-0000-4000-8000-000000000015"
_BASE_SESSION_2 = "00000000-0000-4000-8000-000000000016"
_BASE_BATCH_1 = "00000000-0000-4000-8000-00000000001f"
_BASE_BATCH_2 = "00000000-0000-4000-8000-000000000020"


def standard_event(sequence, kind, *, ms=None, data=None, event_id=None, planning_ms=0):
    sim = (sequence - 1) * 1000 if ms is None else ms
    return {
        "event_id": event_id or f"00000000-0000-4000-8000-{sequence:012d}",
        "sequence": sequence,
        "type": kind,
        "phase": "playtest",
        "clock": {
            "elapsed_ms": sim + planning_ms,
            "simulation_ms": sim,
            "planning_ms": planning_ms,
            "background_ms": 0,
            "excluded_ms": 0,
        },
        "data": {} if data is None else data,
    }


def standard_batch(
    round_=None,
    *,
    finished=False,
    outcome="completed",
    coverage="from_start",
    events=None,
    tester_id=_BASE_TESTER_ID,
    run_id=_BASE_RUN_ID,
    session_id=_BASE_SESSION_1,
    batch_id=_BASE_BATCH_1,
    comment=None,
):
    if events is None:
        events = [
            standard_event(1, "run_started", ms=0),
            standard_event(2, "checkpoint", ms=1000, data={"name": "intro"}),
            standard_event(3, "checkpoint", ms=2000, data={"name": "movement"}),
            standard_event(
                4, "custom_event", ms=3000, data={"name": "action", "properties": {"kind": "scout", "cost": 30}}
            ),
            standard_event(5, "run_finished", ms=4000, data={"outcome": outcome})
            if finished
            else standard_event(5, "checkpoint", ms=4000, data={"name": "finish"}),
        ]
    body = {
        "schema_version": "1.0",
        "adapter": "standard-1",
        "collection_id": str(round_.collection_id) if round_ else "00000000-0000-4000-8000-000000000001",
        "build_id": str(round_.build_id) if round_ else "00000000-0000-4000-8000-000000000002",
        "round_id": str(round_.pk) if round_ else "00000000-0000-4000-8000-000000000003",
        "tester_id": tester_id,
        "run_id": run_id,
        "session_id": session_id,
        "batch_id": batch_id,
        "participation_version": "playtests-v1",
        "coverage": coverage,
        "events": events,
    }
    if comment is not None:
        body["comment"] = comment
    return body


def standard_resumed_batch(base, *, outcome="completed", finish=True):
    events = [
        standard_event(6, "session_started", ms=0, data={"mode": "resume"}),
        standard_event(7, "checkpoint", ms=1000, data={"name": "intro"}),
        standard_event(8, "checkpoint", ms=2000, data={"name": "movement"}),
        standard_event(9, "checkpoint", ms=3000, data={"name": "finish"}),
        standard_event(10, "run_finished", ms=4000, data={"outcome": outcome})
        if finish
        else standard_event(10, "checkpoint", ms=4000, data={"name": "finish"}),
    ]
    return {
        **deepcopy(base),
        "session_id": _BASE_SESSION_2,
        "batch_id": _BASE_BATCH_2,
        "events": events,
    }


def starter_adapter(name="starter-1", ruleset="starter-1"):
    return Adapter(
        name,
        "Starter",
        "apps.playtests.adapters.starter",
        ROOT / "starter/batch.schema.json",
        ROOT / "starter/manifest.json",
        (ruleset,),
    )


class StreamingClient(Client):
    """The same JSON assertions work for buffered and streaming responses."""

    def _parse_json(self, response, **extra):
        if response.streaming:
            if not hasattr(response, "_json"):
                content = b"".join(response.streaming_content)
                response.streaming_content = [content]
                response._json = json.loads(content, **extra)
            return response._json
        return super()._parse_json(response, **extra)


def create_build(**kwargs):
    kwargs.setdefault("adapter", "standard-1")
    kwargs.setdefault("ruleset", "standard-1")
    if kwargs["adapter"] == "standard-1" and "telemetry_definition" not in kwargs:
        kwargs["telemetry_definition"] = deepcopy(TEST_DEFINITION)
    build = PlaytestBuild(**kwargs)
    build.save()
    return build


def healthy_purge():
    now = timezone.now()
    MaintenanceHeartbeat.objects.update_or_create(
        name="purge_playtests", defaults={"last_run_at": now, "last_success_at": now, "last_failures": ""}
    )
    clear_retention_cache()


class ProjectFixture(TestCase):
    client_class = StreamingClient

    def _pre_setup(self):
        clear_retention_cache()
        super()._pre_setup()
        self.addCleanup(clear_retention_cache)

    @classmethod
    def setUpTestData(cls):
        if settings.PLAYTESTS_COLLECTION_ENABLED and settings.MAINTENANCE_MAX_AGE_MINUTES:
            healthy_purge()
        cls.operator = User.objects.create_superuser("operator", "operator@example.invalid", "test-password")
        cls.reader = User.objects.create_user("reader", "reader@example.invalid")
        cls.reviewer = User.objects.create_user("reviewer", "reviewer@example.invalid")
        cls.stranger = User.objects.create_user("stranger", "stranger@example.invalid")
        cls.owner = User.objects.create_user("owner", "owner@example.invalid")
        cls.studio = Studio.objects.create(name="Studio A", slug="studio-a")
        cls.project = Project.objects.create(studio=cls.studio, title="Game A", slug="game-a")
        cls.other_project = Project.objects.create(studio=cls.studio, title="Game B", slug="game-b")
        other_studio = Studio.objects.create(name="Studio B", slug="studio-b")
        cls.third_project = Project.objects.create(studio=other_studio, title="Game C", slug="game-c")
        cls.lab = PlaytestProject.objects.create(project=cls.project, is_enabled=True)
        cls.other_lab = PlaytestProject.objects.create(project=cls.other_project)
        cls.third_lab = PlaytestProject.objects.create(project=cls.third_project)
        cls.membership = PlaytestMembership.objects.create(project=cls.lab, user=cls.reader)
        PlaytestMembership.objects.create(project=cls.lab, user=cls.reviewer, role="reviewer")


class LabFixture(ProjectFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.build = create_build(project=cls.lab, label="Build A", source_revision="fixture-commit-a")
        cls.other_build = create_build(project=cls.other_lab, label="Build B", source_revision="fixture-commit-b")
        cls.round = PlaytestRound.objects.create(
            build=cls.build, label="Round A", question="What happens at the start?", is_test=True
        )
        cls.other_round = PlaytestRound.objects.create(
            build=cls.other_build, label="Round B", question="What do players use?", is_test=True
        )

    def detail(self, project=None):
        return reverse("playtests:project", args=[(project or self.lab).pk])


class ProjectAccessTests(LabFixture):
    def test_legacy_build_rejects_standard_definition_and_has_no_public_label(self):
        adapter = starter_adapter()
        with patch.dict(ADAPTERS, {adapter.name: adapter}):
            legacy_build = create_build(
                project=self.lab, label="Legacy", source_revision="legacy", adapter=adapter.name, ruleset="starter-1"
            )
            legacy_round = PlaytestRound.objects.create(build=legacy_build, label="Legacy round", question="Legacy?")
            self.assertEqual(self.client.get(reverse("playtests:label", args=[legacy_round.pk])).status_code, 404)
            legacy_build.telemetry_definition = deepcopy(DEFAULT_DEFINITION)
            with self.assertRaises(ValidationError):
                legacy_build.save()

    def test_project_rounds_are_paginated_and_preserve_build_filter(self):
        PlaytestRound.objects.bulk_create(
            [PlaytestRound(build=self.build, label=f"Round {n}", question="Question?") for n in range(50)]
        )
        other_build = create_build(project=self.lab, label="Another build", source_revision="other")
        PlaytestRound.objects.create(build=other_build, label="Excluded", question="Question?")
        self.client.force_login(self.reader)
        url = reverse("playtests:review_project", args=[self.lab.pk])
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, {"build": str(self.build.pk), "page": 1})
        initial_count = len(queries)
        for i in range(3):
            create_build(project=self.lab, label=f"Extra {i}", source_revision=f"extra-{i}")
        with self.assertNumQueries(initial_count):
            self.client.get(url, {"build": str(self.build.pk), "page": 1})
        page = response.context["rounds"]
        self.assertEqual(len(page), 50)
        self.assertEqual(page.paginator.count, 51)
        self.assertContains(response, f"?build={self.build.pk}&amp;page=2")
        self.assertNotContains(response, "Excluded")
        second = self.client.get(url, {"build": str(self.build.pk), "page": 2})
        self.assertEqual(len(second.context["rounds"]), 1)
        self.assertTrue(set(r.pk for r in page).isdisjoint(r.pk for r in second.context["rounds"]))
        self.assertContains(second, f"?build={self.build.pk}&amp;page=1")
        self.assertEqual(self.client.get(url, {"page": 0}).status_code, 404)

    def test_assignment_is_required_even_for_studio_owner_and_members(self):
        self.assertQuerySetEqual(PlaytestProject.objects.visible_to(self.owner), [])
        self.assertEqual(list(PlaytestProject.objects.visible_to(self.reader)), [self.lab])
        self.assertEqual(list(PlaytestProject.objects.visible_to(AnonymousUser())), [])

    def test_non_registry_member_reader_can_only_see_assigned_project(self):
        self.client.force_login(self.reader)
        response = self.client.get(reverse("playtests:projects"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([p["id"] for p in response.json()["projects"]], [str(self.lab.pk)])
        self.assertEqual(self.client.get(self.detail()).status_code, 200)
        for lab in (self.other_lab, self.third_lab):
            with self.subTest(project=lab.pk):
                self.assertEqual(self.client.get(self.detail(lab)).status_code, 404)

    def test_private_responses_are_not_cached_or_indexed(self):
        self.client.force_login(self.reader)
        response = self.client.get(self.detail())
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("noindex", response["X-Robots-Tag"])

    def test_build_round_and_download_cannot_cross_project(self):
        self.client.force_login(self.reader)
        for suffix, obj in (("build", self.build), ("round", self.round)):
            self.assertEqual(
                self.client.get(reverse(f"playtests:{suffix}", args=[self.lab.pk, obj.pk])).status_code, 200
            )
        for name, args in (
            ("build", [self.lab.pk, self.other_build.pk]),
            ("round", [self.lab.pk, self.other_round.pk]),
            ("export", [self.other_lab.pk]),
        ):
            with self.subTest(route=name):
                self.assertEqual(self.client.get(reverse(f"playtests:{name}", args=args)).status_code, 404)
        export = self.client.get(reverse("playtests:export", args=[self.lab.pk]))
        self.assertEqual(export.status_code, 200)
        self.assertIn("attachment", export["Content-Disposition"])
        self.assertNotContains(export, "Build B")

    def test_project_listing_uses_only_the_callers_active_role_in_one_query(self):
        PlaytestMembership.objects.create(project=self.other_lab, user=self.reader, role="maintainer")
        PlaytestMembership.objects.create(project=self.third_lab, user=self.reader, role="reviewer", is_active=False)
        self.client.force_login(self.reader)
        url = reverse("playtests:projects")
        # Session, account and the bounded project list, including permissions.
        with self.assertNumQueries(3):
            rows = self.client.get(url).json()["projects"]
        self.assertEqual(
            [(row["id"], row["can_review"]) for row in rows],
            [
                (str(self.lab.pk), False),
                (str(self.other_lab.pk), True),
            ],
        )
        self.client.force_login(self.operator)
        rows = self.client.get(url).json()["projects"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row["can_review"] for row in rows))

    def test_anonymous_inactive_and_revoked_users_lose_access(self):
        self.assertEqual(self.client.get(self.detail()).status_code, 302)
        self.client.force_login(self.reader)
        PlaytestMembership.objects.filter(pk=self.membership.pk).update(is_active=False)
        self.assertEqual(self.client.get(self.detail()).status_code, 404)
        PlaytestMembership.objects.filter(pk=self.membership.pk).update(is_active=True)
        self.assertEqual(self.client.get(self.detail()).status_code, 200)
        self.reader.is_active = False
        self.reader.save()
        self.assertFalse(PlaytestProject.objects.visible_to(self.reader).exists())
        self.assertEqual(self.client.get(self.detail()).status_code, 302)

    def test_roles_do_not_allow_configuration_mutations(self):
        self.assertFalse(can_review(self.reader, self.lab))
        self.assertTrue(can_review(self.reviewer, self.lab))
        self.assertFalse(can_review(self.reviewer, self.other_lab))
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.post(self.detail(), {"is_enabled": False}).status_code, 405)
        self.lab.refresh_from_db()
        self.assertTrue(self.lab.is_enabled)

    def test_operator_permission_is_explicit_and_requires_active_staff(self):
        permission = Permission.objects.get(codename="manage_playtests")
        self.stranger.user_permissions.add(permission)
        self.assertFalse(is_operator(self.stranger))
        self.stranger.is_staff = True
        self.stranger.save()
        self.assertTrue(is_operator(self.stranger))
        self.assertEqual(PlaytestProject.objects.visible_to(self.stranger).count(), 3)
        self.stranger.is_active = False
        self.assertFalse(is_operator(self.stranger))

    def test_archiving_preserves_access_and_collection_stays_off(self):
        self.assertFalse(settings.PLAYTESTS_COLLECTION_ENABLED)
        self.lab.is_enabled = False
        self.lab.is_archived = True
        self.lab.save()
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(self.detail()).status_code, 200)
        self.assertFalse(self.round.accepts_collection)
        self.assertEqual(
            self.client.post("/api/playtests/v1/batches/", {}, content_type="application/json").status_code, 503
        )

    def test_deactivating_user_revokes_access_without_deleting_team_work(self):
        self.reader.is_active = False
        self.reader.save()
        self.assertFalse(PlaytestProject.objects.visible_to(self.reader).exists())
        self.assertTrue(PlaytestProject.objects.filter(pk=self.lab.pk).exists())
        self.assertTrue(
            PlaytestMembership.objects.filter(project=self.lab, user=self.reviewer, is_active=True).exists()
        )


class LifecycleTests(LabFixture):
    def test_legacy_build_cannot_add_a_standard_definition_or_publish_a_label(self):
        from playtest_lab.definitions import DEFAULT_DEFINITION

        adapter = starter_adapter()
        with patch.dict(ADAPTERS, {adapter.name: adapter}):
            legacy_build = create_build(
                project=self.lab, label="Legacy", source_revision="legacy", adapter=adapter.name, ruleset="starter-1"
            )
            legacy_round = PlaytestRound.objects.create(build=legacy_build, label="Legacy round", question="Legacy?")
            legacy_build.telemetry_definition = DEFAULT_DEFINITION
            with self.assertRaises(ValidationError):
                legacy_build.save()
            self.assertEqual(self.client.get(reverse("playtests:label", args=[legacy_round.pk])).status_code, 404)

    def test_database_constraints_reject_invalid_window_without_model_validation(self):
        now = timezone.now()
        for values in (
            {"opened_at": now, "closes_at": None},
            {"opened_at": now, "closes_at": now + timedelta(days=31)},
            {"closed_at": now},
        ):
            with self.subTest(values=values), self.assertRaises(IntegrityError), transaction.atomic():
                PlaytestRound.objects.filter(pk=self.round.pk).update(**values)

    @override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
    def test_global_project_pause_revocation_and_deadline_gate_collection(self):
        healthy_purge()
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.save()
        self.round.open()
        self.assertFalse(self.round.accepts_collection)
        self.round.collection_paused = False
        self.round.save()
        self.assertTrue(self.round.accepts_collection)
        with patch("apps.playtests.models.timezone.now", return_value=self.round.upload_deadline):
            self.assertFalse(self.round.accepts_collection)
            self.assertEqual(self.round.status, "closed")
        self.round.revoke()
        self.round.collection_paused = False
        self.round.save()
        self.assertFalse(self.round.accepts_collection)
        self.round.collection_revoked_at = None
        with self.assertRaises(ValidationError):
            self.round.save()

    def test_project_and_studio_are_protected_from_cascade_deletion(self):
        for obj in (self.project, self.studio):
            with self.subTest(model=type(obj).__name__), self.assertRaises(ProtectedError):
                obj.delete()
        self.assertTrue(Project.objects.filter(pk=self.project.pk).exists())

    def test_project_can_be_deleted_normally_without_lab(self):
        plain = Project.objects.create(studio=self.studio, title="Sin Lab", slug="plain")
        plain.delete()
        self.assertFalse(Project.objects.filter(pk=plain.pk).exists())

    def test_membership_is_unique_and_archived_project_cannot_be_enabled(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            PlaytestMembership.objects.create(project=self.lab, user=self.reader)
        self.lab.is_archived = True
        with self.assertRaises(ValidationError):
            self.lab.full_clean()

    def test_build_identity_is_immutable(self):
        self.build.project = self.other_lab
        with self.assertRaises(ValidationError):
            self.build.save()
        self.build.refresh_from_db()
        self.build.source_revision = "another-export"
        with self.assertRaises(ValidationError):
            self.build.save()

    def test_build_release_notes_stay_editable_and_are_exported(self):
        self.build.release_notes = "0.3.4 · 2026-11-03\nVuelve la escala original."
        self.build.save()
        self.client.force_login(self.operator)
        export = self.client.get(reverse("playtests:export", args=[self.lab.pk]))
        self.assertIn("Vuelve la escala original.", export.content.decode())

    def test_open_close_and_reopen_rules(self):
        self.round.closes_at = timezone.now() + timedelta(days=7)
        self.round.save()
        self.round.open()
        self.assertEqual(self.round.status, "open")
        self.assertFalse(self.round.accepts_collection)
        old_id = self.round.collection_id
        self.round.close()
        self.assertEqual(self.round.status, "closed")
        self.assertEqual(self.round.collection_id, old_id)
        with self.assertRaises(ValidationError):
            self.round.open()

    def test_round_window_cannot_exceed_thirty_days_or_be_extended(self):
        self.round.closes_at = timezone.now() + timedelta(days=31)
        self.round.save()
        with self.assertRaises(ValidationError):
            self.round.open()
        self.round.closes_at = timezone.now() + timedelta(days=2)
        self.round.save()
        self.round.open()
        self.round.closes_at += timedelta(days=1)
        with self.assertRaises(ValidationError):
            self.round.save()

    def test_round_build_and_collection_identity_are_immutable(self):
        self.round.build = self.other_build
        with self.assertRaises(ValidationError):
            self.round.save()
        self.round.refresh_from_db()
        self.round.collection_id = uuid.uuid4()
        with self.assertRaises(ValidationError):
            self.round.save()

    def test_disabled_project_cannot_open_round(self):
        self.other_round.closes_at = timezone.now() + timedelta(days=1)
        self.other_round.save()
        with self.assertRaises(ValidationError):
            self.other_round.open()


class AdminAccessTests(LabFixture):
    def test_admin_creates_build_round_and_performs_lifecycle_actions(self):
        self.client.force_login(self.operator)
        response = self.client.post(
            reverse("admin:playtests_playtestbuild_add"),
            {
                "project": self.lab.pk,
                "label": "Created build",
                "source_revision": "export-fixture-2",
                "adapter": "standard-1",
                "ruleset": "standard-1",
                "telemetry_definition": json.dumps(DEFAULT_DEFINITION),
                "_save": "Save",
            },
        )
        self.assertEqual(response.status_code, 302)
        build = PlaytestBuild.objects.get(label="Created build")
        closes = timezone.localtime(timezone.now() + timedelta(days=3))
        response = self.client.post(
            reverse("admin:playtests_playtestround_add"),
            {
                "build": build.pk,
                "label": "Created round",
                "question": "What is the first power?",
                "player_profile": "Internal team",
                "closes_at_0": closes.strftime("%Y-%m-%d"),
                "closes_at_1": closes.strftime("%H:%M:%S"),
                "is_test": "on",
                "collection_paused": "on",
                "_save": "Save",
            },
        )
        self.assertEqual(response.status_code, 302)
        round_ = PlaytestRound.objects.get(label="Created round")
        for action, expected in (("open_rounds", "open"), ("close_rounds", "closed")):
            response = self.client.post(
                reverse("admin:playtests_playtestround_changelist"),
                {
                    "action": action,
                    "_selected_action": str(round_.pk),
                },
            )
            self.assertEqual(response.status_code, 302)
            round_.refresh_from_db()
            self.assertEqual(round_.status, expected)
        response = self.client.post(
            reverse("admin:playtests_playtestround_changelist"),
            {
                "action": "open_rounds",
                "_selected_action": str(round_.pk),
            },
            follow=True,
        )
        self.assertContains(response, "Create another round")
        round_.refresh_from_db()
        self.assertEqual(round_.status, "closed")

    def test_staff_with_all_model_permissions_still_needs_operator_permission(self):
        self.reader.is_staff = True
        self.reader.save()
        self.reader.user_permissions.add(
            *Permission.objects.filter(content_type__app_label="playtests").exclude(codename="manage_playtests")
        )
        self.client.force_login(self.reader)
        for name in ("playtestproject", "playtestmembership", "playtestbuild", "playtestround"):
            with self.subTest(model=name):
                self.assertEqual(self.client.get(reverse(f"admin:playtests_{name}_changelist")).status_code, 403)
        self.assertEqual(
            self.client.get(reverse("admin:playtests_playtestproject_change", args=[self.other_lab.pk])).status_code,
            403,
        )

    def test_operator_can_administer_without_registry_or_auth_model_permissions(self):
        self.stranger.is_staff = True
        self.stranger.save()
        self.stranger.user_permissions.add(Permission.objects.get(codename="manage_playtests"))
        self.client.force_login(self.stranger)
        for name in ("playtestproject", "playtestmembership", "playtestbuild", "playtestround"):
            with self.subTest(model=name):
                self.assertEqual(self.client.get(reverse(f"admin:playtests_{name}_changelist")).status_code, 200)
                self.assertEqual(self.client.get(reverse(f"admin:playtests_{name}_add")).status_code, 200)

    def test_admin_can_create_configuration_and_membership_for_non_registry_member(self):
        self.client.force_login(self.operator)
        game = Project.objects.create(studio=self.studio, title="Nuevo", slug="new")
        response = self.client.post(
            reverse("admin:playtests_playtestproject_add"), {"project": game.pk, "is_enabled": "on", "_save": "Save"}
        )
        self.assertEqual(response.status_code, 302)
        lab = PlaytestProject.objects.get(project=game)
        response = self.client.post(
            reverse("admin:playtests_playtestmembership_add"),
            {"project": lab.pk, "user": self.stranger.pk, "role": "reader", "is_active": "on", "_save": "Save"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(PlaytestProject.objects.visible_to(self.stranger).filter(pk=lab.pk).exists())

    def test_admin_cannot_delete_lab_or_protected_portfolio(self):
        self.client.force_login(self.operator)
        self.assertEqual(
            self.client.post(
                reverse("admin:playtests_playtestproject_delete", args=[self.lab.pk]), {"post": "yes"}
            ).status_code,
            403,
        )
        for model, obj in (("project", self.project), ("studio", self.studio)):
            with self.subTest(model=model):
                response = self.client.post(reverse(f"admin:registry_{model}_delete", args=[obj.pk]), {"post": "yes"})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(type(obj).objects.filter(pk=obj.pk).exists())
