"""Operator setup and project-scoped configuration downloads for standard telemetry."""

from datetime import timedelta
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_safe

from apps.registry.models import Project, Studio
from playtest_lab.definitions import DEFAULT_DEFINITION

from .models import PlaytestBuild, PlaytestProject, PlaytestRound, PlaytestRun
from .permissions import is_operator
from .privacy import private
from .queries import lab_rounds, project_for
from .review import draw
from .setup_forms import EventFieldFormSet, GameForm, StandardBuildForm, StandardRoundForm, definition_from_forms
from .views import private_json


def denied():
    return HttpResponseForbidden(_("Only an operator can configure collection."))


@private
@require_http_methods(["GET", "POST"])
def new_game(request):
    if not is_operator(request.user):
        return denied()
    form = GameForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            studio = form.cleaned_data["studio"]
            if studio is None:
                studio = Studio.objects.create(name=form.cleaned_data["studio_name"], slug=f"studio-{uuid.uuid4().hex}")
            game = Project.objects.create(
                studio=studio,
                title=form.cleaned_data["title"],
                slug=f"{slugify(form.cleaned_data['title'])[:40] or 'game'}-{uuid.uuid4().hex[:12]}",
            )
            lab = PlaytestProject.objects.create(project=game, is_enabled=True)
        return redirect("playtests:new_build", project_id=lab.pk)
    return draw(
        request,
        "playtests/setup/form.html",
        {"form": form, "heading": _("Create a game"), "submit": _("Create game and configure build")},
    )


@private
@require_http_methods(["GET", "POST"])
def new_build(request, project_id):
    lab = project_for(request.user, project_id)
    if not is_operator(request.user):
        return denied()
    previous = lab.builds.filter(adapter="standard-1").order_by("-created_at").first()
    definition = previous.telemetry_definition if previous else DEFAULT_DEFINITION
    initial = []
    for event in definition["events"]:
        for field in event["fields"] or [{"name": "", "type": "boolean"}]:
            initial.append(
                {
                    "event": event["name"],
                    "field": field["name"],
                    "kind": field["type"],
                    "minimum": field.get("min"),
                    "maximum": field.get("max"),
                    "choices": ", ".join(field.get("choices", [])),
                }
            )
    data = request.POST.copy() if request.method == "POST" else None
    if data is not None and "more_fields" in data:
        try:
            data["events-TOTAL_FORMS"] = str(min(128, max(0, int(data.get("events-TOTAL_FORMS", "0"))) + 1))
        except ValueError:
            return HttpResponseBadRequest(_("Invalid field count."))
    form = StandardBuildForm(data, initial={"checkpoints": "\n".join(definition["checkpoints"])})
    fields = EventFieldFormSet(data, prefix="events", initial=initial)
    if data is not None and "more_fields" not in data:
        valid = form.is_valid() & fields.is_valid()
        if valid:
            try:
                definition = definition_from_forms(form, fields)
                build = PlaytestBuild.objects.create(
                    project=lab,
                    adapter="standard-1",
                    ruleset="standard-1",
                    telemetry_definition=definition,
                    **{key: form.cleaned_data[key] for key in ("label", "source_revision", "release_notes")},
                )
            except (ValueError, ValidationError) as exc:
                form.add_error(None, _("Check event definitions: %(error)s") % {"error": str(exc)})
            else:
                return redirect("playtests:new_round", project_id=lab.pk, build_id=build.pk)
    return draw(request, "playtests/setup/build.html", {"form": form, "fields": fields, "lab": lab})


@private
@require_http_methods(["GET", "POST"])
def new_round(request, project_id, build_id):
    lab = project_for(request.user, project_id)
    if not is_operator(request.user):
        return denied()
    build = get_object_or_404(lab.builds, pk=build_id, adapter="standard-1")
    form = StandardRoundForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            round_ = PlaytestRound.objects.create(
                build=build,
                label=form.cleaned_data["label"],
                question=form.cleaned_data["question"],
                closes_at=timezone.now() + timedelta(days=form.cleaned_data["days"]),
                browser_origin=form.cleaned_data["browser_origin"],
                is_test=form.cleaned_data["is_test"],
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("playtests:connect", project_id=lab.pk, round_id=round_.pk)
    return draw(
        request,
        "playtests/setup/form.html",
        {"form": form, "heading": _("Create a playtest round"), "submit": _("Create paused round"), "lab": lab},
    )


@private
@require_http_methods(["GET", "POST"])
def connect(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = get_object_or_404(lab_rounds(lab), pk=round_id, build__adapter="standard-1")
    error = None
    if request.method == "POST":
        if not is_operator(request.user):
            return denied()
        try:
            with transaction.atomic():
                locked = PlaytestRound.objects.select_for_update().get(pk=round_.pk)
                if request.POST.get("action") == "open":
                    if locked.collection_revoked_at is not None or locked.status == "closed":
                        raise ValidationError(
                            _("This round is closed or revoked. Create another round to enable uploads.")
                        )
                    if not locked.opened_at:
                        locked.open()
                    locked.collection_paused = False
                    locked.save()
                elif request.POST.get("action") == "pause":
                    locked.collection_paused = True
                    locked.save()
                else:
                    return HttpResponseBadRequest(_("Unknown collection action."))
        except ValidationError as exc:
            error = exc
        else:
            return redirect("playtests:connect", project_id=lab.pk, round_id=round_.pk)
    latest = PlaytestRun.objects.visible_to(request.user).filter(round=round_).order_by("-last_received_at").first()
    return draw(
        request,
        "playtests/setup/connect.html",
        {
            "lab": lab,
            "round": round_,
            "latest": latest,
            "operator": is_operator(request.user),
            "collection_enabled": settings.PLAYTESTS_COLLECTION_ENABLED,
            "origin_allowed": not round_.browser_origin or round_.browser_origin in settings.PLAYTESTS_ALLOWED_ORIGINS,
            "error": error,
        },
    )


@private
@require_safe
def client_config(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = get_object_or_404(lab_rounds(lab), pk=round_id, build__adapter="standard-1")
    if round_.closes_at is None:
        return HttpResponseBadRequest(_("Set a scheduled close before downloading client configuration."))
    return private_json(
        {
            "format_version": 1,
            "server_url": settings.PUBLIC_BASE_URL.rstrip("/"),
            "adapter": "standard-1",
            "build_id": str(round_.build_id),
            "round_id": str(round_.pk),
            "collection_id": str(round_.collection_id),
            "closes_at": round_.closes_at.isoformat(),
            "is_test": round_.is_test,
            "definition": round_.build.telemetry_definition,
        },
        attachment=f"playtest-{round_.pk}.json",
    )
