"""Collection configuration JSON routes; the HTML review interface lives in review.py."""

from django.db.models import F, Q, Value
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_safe

from .models import PlaytestBuild, PlaytestProject
from .permissions import REVIEW_ROLES, is_operator
from .privacy import private
from .queries import lab_rounds, project_for


def private_json(data, *, attachment=None):
    response = JsonResponse(data)
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    if attachment:
        response["Content-Disposition"] = f'attachment; filename="{attachment}"'
    return response


def build_data(build):
    return {
        "id": str(build.pk),
        "label": build.label,
        "source_revision": build.source_revision,
        "adapter": build.adapter,
        "ruleset": build.ruleset,
        "release_notes": build.release_notes,
        "telemetry_definition": build.telemetry_definition,
    }


def round_data(round_):
    return {
        "id": str(round_.pk),
        "build_id": str(round_.build_id),
        "label": round_.label,
        "question": round_.question,
        "is_test": round_.is_test,
        "player_profile": round_.player_profile,
        "browser_origin": round_.browser_origin,
        "require_browser_origin": round_.require_browser_origin,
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


def project_data(user):
    # For non-operators visible_to already joins the user's unique active membership.
    visible = PlaytestProject.objects.visible_to(user)
    review = Value(True) if is_operator(user) else Q(memberships__role__in=REVIEW_ROLES)
    return visible.values(
        "id",
        "is_enabled",
        "is_archived",
        title=F("project__title"),
        studio=F("project__studio__name"),
        can_review=review,
    )


@private
@require_safe
def projects(request):
    return private_json({"projects": list(project_data(request.user)[:100])})


@private
@require_safe
def project(request, project_id):
    return private_json(get_object_or_404(project_data(request.user), pk=project_id))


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


@private
@require_safe
def export(request, project_id):
    lab = get_object_or_404(project_data(request.user), pk=project_id)
    builds = PlaytestBuild.objects.filter(project_id=lab["id"])
    return private_json(
        {
            "project": lab,
            "builds": [build_data(item) for item in builds.order_by("created_at")[:100]],
            "rounds": [round_data(item) for item in lab_rounds(lab["id"]).order_by("created_at")[:100]],
            "scope": "configuration_only",
            "limit_per_collection": 100,
        },
        attachment=f"playtest-project-{project_id}.json",
    )
