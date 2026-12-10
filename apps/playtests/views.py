"""Collection configuration JSON retained alongside the separate review interface."""

from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_safe

from .models import PlaytestProject
from .permissions import can_review
from .privacy import private


def private_json(data, *, attachment=None):
    response = JsonResponse(data)
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    if attachment:
        response["Content-Disposition"] = f'attachment; filename="{attachment}"'
    return response


def project_for(user, pk):
    return get_object_or_404(
        PlaytestProject.objects.visible_to(user).select_related("project__studio"),
        pk=pk,
    )


def build_data(build):
    return {
        "id": str(build.pk),
        "label": build.label,
        "source_revision": build.source_revision,
        "adapter": build.adapter,
        "ruleset": build.ruleset,
        "release_notes": build.release_notes,
    }


def round_data(round_):
    return {
        "id": str(round_.pk),
        "build_id": str(round_.build_id),
        "label": round_.label,
        "question": round_.question,
        "player_profile": round_.player_profile,
        "browser_origin": round_.browser_origin,
        "collection_id": str(round_.collection_id),
        "status": round_.status,
        "opened_at": round_.opened_at,
        "closes_at": round_.closes_at,
        "closed_at": round_.closed_at,
        "upload_deadline": round_.upload_deadline,
        "collection_paused": round_.collection_paused,
        "comments_enabled": round_.comments_enabled,
        "collection_revoked_at": round_.collection_revoked_at,
        "accepts_collection": round_.accepts_collection,
    }


def project_data(project, user):
    return {
        "id": str(project.pk),
        "title": project.project.title,
        "studio": project.project.studio.name,
        "is_enabled": project.is_enabled,
        "is_archived": project.is_archived,
        "can_review": can_review(user, project),
    }


@private
@require_safe
def projects(request):
    visible = PlaytestProject.objects.visible_to(request.user).select_related("project__studio")
    # Configuration-only bounded listing. The review interface is review.
    return private_json({"projects": [project_data(item, request.user) for item in visible[:100]]})


@private
@require_safe
def project(request, project_id):
    return private_json(project_data(project_for(request.user, project_id), request.user))


@private
@require_safe
def build(request, project_id, build_id):
    lab = project_for(request.user, project_id)
    return private_json(build_data(get_object_or_404(lab.builds.all(), pk=build_id)))


@private
@require_safe
def round_detail(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = get_object_or_404(
        lab_rounds(lab),
        pk=round_id,
    )
    return private_json(round_data(round_))


def lab_rounds(lab):
    from .models import PlaytestRound

    return PlaytestRound.objects.filter(build__project=lab).select_related("build__project")


@private
@require_safe
def export(request, project_id):
    lab = project_for(request.user, project_id)
    return private_json(
        {
            "project": project_data(lab, request.user),
            "builds": [build_data(item) for item in lab.builds.order_by("created_at")[:100]],
            "rounds": [round_data(item) for item in lab_rounds(lab).order_by("created_at")[:100]],
            "scope": "configuration_only",
            "limit_per_collection": 100,
        },
        attachment=f"playtest-project-{lab.pk}.json",
    )
