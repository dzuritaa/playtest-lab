"""Shared panel/API configuration operations. No HTTP dependencies."""

from datetime import datetime, timedelta
import json
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.registry.models import Project, Studio
from playtest_lab.definitions import DEFAULT_DEFINITION
from playtest_lab.label import build_label, label_configuration, label_sha256
from playtest_lab.manifest import ManifestError, validate_manifest

from .collection import retention_blocked
from .models import PlaytestBuild, PlaytestProject, PlaytestRound
from .policy import limits


@transaction.atomic
def create_game(title, *, studio=None, studio_name=""):
    if studio is None:
        studio = Studio(name=studio_name, slug=f"studio-{uuid.uuid4().hex}")
        studio.full_clean()
        studio.save()
    game = Project(studio=studio, title=title, slug=f"game-{uuid.uuid4().hex}")
    game.full_clean()
    game.save()
    return PlaytestProject.objects.create(project=game, is_enabled=True)


def create_build(project, definition, **values):
    return PlaytestBuild.objects.create(
        project=project, adapter="standard-1", ruleset="standard-1", telemetry_definition=definition, **values
    )


def create_round(build, *, is_test=True, comments_enabled=False, **values):
    return PlaytestRound.objects.create(build=build, is_test=is_test, comments_enabled=comments_enabled, **values)


@transaction.atomic
def create_tutorial_round(project):
    """Match the bundled sample tutorial (Unity / Godot) without accepting overrides from the form."""
    build = create_build(
        project, DEFAULT_DEFINITION, label=_("Sample tutorial (Unity / Godot)"), source_revision="unity-tutorial"
    )
    return create_round(
        build,
        label=_("Connection test"),
        question=_("Did the game send all three checkpoints and the end of the run?"),
        closes_at=timezone.now() + timedelta(days=7),
    )


def confirm_human_collection(round_, confirmed_label):
    if not settings.PLAYTESTS_COLLECTION_ENABLED or not settings.MAINTENANCE_MAX_AGE_MINUTES or retention_blocked():
        raise ValidationError(_("Collection and current retention maintenance are required for human playtests."))
    if not round_.build.project.is_enabled or round_.build.project.is_archived:
        raise ValidationError(_("Enable the project before opening the round."))
    if round_.browser_origin and round_.browser_origin not in settings.PLAYTESTS_ALLOWED_ORIGINS:
        raise ValidationError(_("Ask the operator to allow this Web build origin before opening the round."))
    if not round_.closes_at:
        raise ValidationError(_("Set a scheduled close before opening the round."))
    label = round_label(round_)
    if (
        not confirmed_label
        or confirmed_label != label_sha256(label)
        or label["operator"]["name"] != settings.PLAYTESTS_OPERATOR_NAME
        or label["operator"]["contact"] != settings.PLAYTESTS_OPERATOR_CONTACT
        or label["destination"]["server_url"] != settings.PUBLIC_BASE_URL
    ):
        raise ValidationError(_("Review the current data label, consent and deletion contact before enabling uploads."))


@transaction.atomic
def set_collection(round_, action, *, confirmed_label=None):
    locked = PlaytestRound.objects.select_for_update().select_related("build__project").get(pk=round_.pk)
    if action == "open":
        if locked.collection_revoked_at is not None or locked.status == "closed":
            raise ValidationError(_("This round is closed or revoked. Create another round to enable uploads."))
        if not locked.is_test and confirmed_label is not None:
            confirm_human_collection(locked, confirmed_label)
        if not locked.opened_at:
            locked.open()
        locked.collection_paused = False
    elif action == "pause":
        locked.collection_paused = True
    else:
        raise ValidationError(_("Unknown collection action."))
    locked.save()
    return locked


def base_configuration(round_):
    if round_.closes_at is None:
        raise ValidationError("Set a scheduled close before downloading client configuration.")
    return {
        "format_version": 1,
        "server_url": settings.PUBLIC_BASE_URL.rstrip("/"),
        "adapter": "standard-1",
        "build_id": str(round_.build_id),
        "round_id": str(round_.pk),
        "collection_id": str(round_.collection_id),
        "closes_at": round_.closes_at.isoformat(),
        "is_test": round_.is_test,
        "definition": round_.build.telemetry_definition,
    }


def round_label(round_):
    if round_.label_canonical is not None:
        return json.loads(bytes(round_.label_canonical))
    return build_label(
        base_configuration(round_),
        operator_name=settings.PLAYTESTS_OPERATOR_NAME,
        operator_contact=settings.PLAYTESTS_OPERATOR_CONTACT,
        game_title=round_.build.project.project.title,
        studio_name=round_.build.project.project.studio.name,
        comments_stored=round_.comments_enabled,
        comment_limits=limits(round_.build.project),
    )


def client_configuration(round_):
    label = round_label(round_)
    config = label_configuration(label)
    config["label_status"] = round_.label_status
    config["label_sha256"] = round_.label_sha256 or label_sha256(label)
    return config


@transaction.atomic
def apply_manifest(project, manifest, *, dry_run=False):
    validate_manifest(manifest)
    if manifest["project_id"] != str(project.pk):
        raise ManifestError("project_mismatch", "/project_id")
    # One lock for all configuration writes to this project, including first creation.
    project = PlaytestProject.objects.select_for_update().get(pk=project.pk)
    build_spec, round_spec = manifest["build"], manifest["round"]
    build_values = {
        "project_id": project.pk,
        "adapter": "standard-1",
        "ruleset": "standard-1",
        "label": build_spec["label"],
        "source_revision": build_spec["source_revision"],
        "release_notes": build_spec["release_notes"],
        "telemetry_definition": build_spec["definition"],
    }
    build = PlaytestBuild.objects.filter(pk=build_spec["id"]).first()
    new_build = build is None
    if build is None:
        build = PlaytestBuild(id=build_spec["id"], **build_values)
        try:
            build.full_clean()
        except ValidationError as exc:
            field = next(iter(getattr(exc, "message_dict", {})), "")
            raise ManifestError(
                "configuration_invalid", "/build/" + field, "Check build fields and definition."
            ) from exc
    elif any(getattr(build, key) != value for key, value in build_values.items()):
        raise ManifestError("build_conflict", "/build", "Use a new build ID when changing its definition or context.")
    round_values = {
        "build_id": build.pk,
        "label": round_spec["label"],
        "question": round_spec["question"],
        "closes_at": datetime.fromisoformat(round_spec["closes_at"]),
        "is_test": round_spec["is_test"],
        "browser_origin": round_spec["browser_origin"],
    }
    round_ = PlaytestRound.objects.filter(pk=round_spec["id"]).first()
    new_round = round_ is None
    # Older manifests omit this choice. Reapplying them must preserve existing rounds.
    if new_round or "comments_enabled" in round_spec:
        round_values["comments_enabled"] = round_spec.get("comments_enabled", False)
    if round_ is None:
        if (
            not timezone.now()
            < round_values["closes_at"]
            <= timezone.now() + timedelta(days=PlaytestRound.MAX_OPEN_DAYS)
        ):
            raise ManifestError(
                "round_window_invalid", "/round/closes_at", "A new round must close in the next 30 days."
            )
        round_ = PlaytestRound(id=round_spec["id"], **round_values)
        try:
            round_.full_clean(exclude=["build"] if new_build else None)
        except ValidationError as exc:
            field = next(iter(getattr(exc, "message_dict", {})), "")
            raise ManifestError("configuration_invalid", "/round/" + field, "Check round fields and dates.") from exc
    elif any(getattr(round_, key) != value for key, value in round_values.items()):
        raise ManifestError("round_conflict", "/round", "Use a new round ID when changing its context.")
    if not dry_run:
        if new_build:
            build.save()
        if new_round:
            round_.save()
    return {
        "dry_run": dry_run,
        "build": {"id": str(build.pk), "action": "create" if new_build else "unchanged"},
        "round": {"id": str(round_.pk), "action": "create_paused" if new_round else "unchanged"},
    }
