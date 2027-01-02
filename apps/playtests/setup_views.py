"""Operator setup and project-scoped configuration downloads for standard telemetry."""

from datetime import timedelta
import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_safe

from playtest_lab.definitions import DEFAULT_DEFINITION
from playtest_lab.label import canonical_bytes, label_sha256, short_hash

from .cloud.policy import available, cloud_project, create_owned_game, owned_studio, participant_limit
from .collection import retention_blocked
from .configuration import (
    client_configuration,
    create_build,
    create_game,
    create_round,
    create_tutorial_round,
    round_label,
    set_collection,
)
from .goals import GOALS
from .models import PlaytestRound, PlaytestRun
from .permissions import can_configure, is_operator
from .privacy import private
from .queries import lab_rounds, project_for
from .review import draw
from .setup_forms import (
    EventFieldFormSet,
    GameForm,
    GameTitleForm,
    StandardBuildForm,
    StandardRoundForm,
    definition_from_forms,
)
from .views import private_json

logger = logging.getLogger(__name__)


def denied():
    return HttpResponseForbidden(_("Only a project maintainer or an operator can configure collection."))


@private
@require_http_methods(["GET", "POST"])
def new_game(request):
    operator = is_operator(request.user)
    account = None if operator else owned_studio(request)
    if not operator and account is None:
        return denied()
    form = (GameForm if operator else GameTitleForm)(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                if account:
                    lab = create_owned_game(request.user, form.cleaned_data["title"])
                else:
                    lab = create_game(**form.cleaned_data)
                if "tutorial" in request.POST:
                    round_ = create_tutorial_round(lab)
                    return redirect("playtests:connect", project_id=lab.pk, round_id=round_.pk)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            return redirect("playtests:new_build", project_id=lab.pk)
    return draw(
        request,
        "playtests/setup/form.html",
        {
            "form": form,
            "heading": _("Create a game"),
            "submit": _("Create game and configure build"),
            "offer_tutorial": True,
        },
    )


@private
@require_http_methods(["GET", "POST"])
def new_build(request, project_id):
    lab = project_for(request.user, project_id)
    if not can_configure(request.user, lab):
        return denied()
    previous = lab.builds.filter(adapter="standard-1").order_by("-created_at").first()
    if request.method == "POST" and "tutorial" in request.POST and not previous:
        round_ = create_tutorial_round(lab)
        return redirect("playtests:connect", project_id=lab.pk, round_id=round_.pk)
    goal = request.GET.get("goal", "")
    preset = GOALS.get(goal)
    definition = previous.telemetry_definition if previous else DEFAULT_DEFINITION
    if preset:
        definition = {"checkpoints": preset["points"], "events": []}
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
                build = create_build(
                    lab,
                    definition,
                    **{key: form.cleaned_data[key] for key in ("label", "source_revision", "release_notes")},
                )
            except (ValueError, ValidationError) as exc:
                form.add_error(None, _("Check checkpoints and custom events: %(error)s") % {"error": str(exc)})
            else:
                return redirect(
                    reverse("playtests:new_round", args=[lab.pk, build.pk], query={"goal": goal} if preset else None)
                )
    return draw(
        request,
        "playtests/setup/build.html",
        {
            "form": form,
            "fields": fields,
            "lab": lab,
            "offer_tutorial": not previous,
            "goals": GOALS,
            "goal": goal,
            "preset": preset,
        },
    )


@private
@require_http_methods(["GET", "POST"])
def new_round(request, project_id, build_id):
    lab = project_for(request.user, project_id)
    if not can_configure(request.user, lab):
        return denied()
    build = get_object_or_404(lab.builds, pk=build_id, adapter="standard-1")
    preset = GOALS.get(request.GET.get("goal", ""))
    initial = {}
    if preset:
        initial = {"question": preset["question"], "label": build.label}
    if request.GET.get("players") == "1" and not settings.PLAYTESTS_LOCAL_ONLY:
        initial["human_playtest"] = True
        previous = build.rounds.filter(is_test=True).first()
        if previous:
            initial.update(question=previous.question, label=_("Player test"))
    form = StandardRoundForm(
        request.POST if request.method == "POST" else None,
        initial=initial,
        max_participants=settings.PLAYTESTS_CLOUD_MAX_PARTICIPANTS if cloud_project(lab) else None,
    )
    if settings.PLAYTESTS_LOCAL_ONLY:
        del form.fields["human_playtest"]
    if request.method == "POST" and form.is_valid():
        try:
            round_ = create_round(
                build,
                label=form.cleaned_data["label"],
                question=form.cleaned_data["question"],
                closes_at=timezone.now() + timedelta(days=form.cleaned_data["days"]),
                browser_origin=form.cleaned_data["browser_origin"],
                is_test=not form.cleaned_data.get("human_playtest"),
                comments_enabled=form.cleaned_data["comments_enabled"],
                participant_limit=form.cleaned_data.get("participant_limit"),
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


def connection_checks(round_, *, latest, operator, can_open, closed, tutorial):
    """Ordered first-run checklist; the same conditions as ingestion admission, with one next step each."""
    lab = round_.build.project
    server_on = settings.PLAYTESTS_COLLECTION_ENABLED
    retention_ok = not (server_on and retention_blocked())
    if not server_on:
        server_hint = _(
            "Server collection is disabled. The operator must enable PLAYTESTS_COLLECTION_ENABLED in the server environment."
        )
    elif not retention_ok:
        server_hint = (
            _(
                "Uploads are paused because retention maintenance failed or is overdue. Check playtest_status --check "
                "and restore the maintenance service. Uploads resume automatically after recovery."
            )
            if operator
            else _("Uploads are paused while the operator restores retention maintenance. They resume automatically.")
        )
    else:
        server_hint = ""
    if closed:
        round_ok, round_hint = False, _("This round is closed. Create another round to collect again.")
    elif not round_.closes_at:
        round_ok, round_hint = False, _("Set a scheduled close before downloading client configuration.")
    elif round_.opened_at and not round_.collection_paused:
        round_ok, round_hint = True, ""
    elif can_open:
        round_ok, round_hint = False, _("Select Open round and enable uploads below.")
    elif round_.is_test:
        round_ok, round_hint = False, _("Ask a maintainer or operator to open this test round.")
    else:
        round_ok, round_hint = False, _("An operator opens rounds for human playtesters. Ask them to open this one.")
    checks = [
        # alert: a server-wide problem is announced once on page load, never on each silent poll.
        {"label": _("Server accepts uploads"), "ok": server_on and retention_ok, "hint": server_hint, "alert": True},
        {
            "label": _("Project is enabled"),
            "ok": lab.is_enabled and not lab.is_archived,
            "hint": _("The operator has disabled or archived this project."),
        },
        {"label": _("Round is open"), "ok": round_ok, "hint": round_hint},
    ]
    if round_.browser_origin:
        checks.append(
            {
                "label": _("Web build origin is allowed"),
                "ok": round_.browser_origin in settings.PLAYTESTS_ALLOWED_ORIGINS,
                "hint": _("Ask the operator to add %(origin)s to PLAYTESTS_ALLOWED_ORIGINS.")
                % {"origin": round_.browser_origin},
            }
        )
    checks.append(
        {
            "label": _("First upload received"),
            "ok": latest is not None,
            "hint": _(
                "Start the Unity or Godot sample, accept sharing and complete the tutorial. This list updates by itself."
            )
            if tutorial
            else _("Play the configured build and opt in to sharing. This list updates by itself."),
        }
    )
    return checks


@private
@require_http_methods(["GET", "POST"])
def connect(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = get_object_or_404(
        lab_rounds(lab).select_related("build__project__project__studio").defer("label_canonical"),
        pk=round_id,
        build__adapter="standard-1",
    )
    error = None
    configurable = can_configure(request.user, lab)
    operator = is_operator(request.user)
    self_service = not round_.is_test and available(request) and cloud_project(lab)
    if request.method == "POST":
        action = request.POST.get("action")
        if not configurable:
            return denied()
        if action == "open" and not round_.is_test and not (operator or self_service):
            return HttpResponseForbidden(_("An operator opens or resumes rounds for human playtesters."))
        try:
            set_collection(
                round_, action, confirmed_label=request.POST.get("confirmed_label", "") if self_service else None
            )
        except ValidationError as exc:
            error = exc
        else:
            # Who changed collection on a shared server; identifiers only, no player data.
            logger.info("playtest_collection_changed action=%s round=%s user=%s", action, round_.pk, request.user.pk)
            return redirect("playtests:connect", project_id=lab.pk, round_id=round_.pk)
    latest = (
        PlaytestRun.objects.visible_to(request.user)
        .filter(round=round_)
        .only("pk")
        .order_by("-last_received_at")
        .first()
    )
    closed = bool(
        round_.collection_revoked_at or round_.closed_at or (round_.closes_at and timezone.now() >= round_.closes_at)
    )
    can_open = (
        configurable
        and (round_.is_test or operator or self_service)
        and not closed
        and round_.closes_at is not None
        and (not round_.opened_at or round_.collection_paused)
    )
    tutorial = round_.is_test and round_.build.telemetry_definition["checkpoints"] == DEFAULT_DEFINITION["checkpoints"]
    checks = connection_checks(
        round_, latest=latest, operator=operator, can_open=can_open, closed=closed, tutorial=tutorial
    )
    polled = request.method == "GET" and request.headers.get("HX-Request") == "true"
    if round_.label_sha256:
        round_label_sha256 = round_.label_sha256
    elif round_.closes_at:
        round_label_sha256 = label_sha256(round_label(round_))
    else:
        round_label_sha256 = None
    return draw(
        request,
        "playtests/setup/_connection_steps.html" if polled else "playtests/setup/connect.html",
        {
            "lab": lab,
            "round": round_,
            "latest": latest,
            "round_label_sha256": round_label_sha256,
            "can_configure": configurable,
            "tutorial": tutorial,
            "can_open": can_open,
            "confirm_privacy": self_service,
            "participant_limit": participant_limit(round_),
            "closed": closed,
            "checks": checks,
            "accepting": all(check["ok"] for check in checks[:-1]),
            "ready": all(check["ok"] for check in checks),
            "polled": polled,
            "error": error,
        },
    )


@private
@require_safe
def client_config(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = get_object_or_404(lab_rounds(lab), pk=round_id, build__adapter="standard-1")
    try:
        config = client_configuration(round_)
    except ValidationError:
        return HttpResponseBadRequest(_("Set a scheduled close before downloading client configuration."))
    return private_json(config, attachment=f"playtest-{round_.label_status}-{round_.pk}.json")


@require_safe
def label_page(request, round_id, as_json=False):
    round_ = get_object_or_404(
        PlaytestRound.objects.select_related("build__project__project__studio"),
        pk=round_id,
        build__adapter="standard-1",
        closes_at__isnull=False,
    )
    if as_json and round_.label_canonical is not None and round_.label_sha256:
        response = HttpResponse(bytes(round_.label_canonical), content_type="application/json; charset=utf-8")
        response["ETag"] = '"' + round_.label_sha256 + '"'
    else:
        label = round_label(round_)
        fingerprint = round_.label_sha256 or label_sha256(label)
        if as_json:
            response = HttpResponse(
                bytes(round_.label_canonical) if round_.label_canonical is not None else canonical_bytes(label),
                content_type="application/json; charset=utf-8",
            )
            response["ETag"] = '"' + fingerprint + '"'
        else:
            response = render(
                request,
                "playtests/label.html",
                {
                    "label": label,
                    "label_sha256": fingerprint,
                    "short_hash": short_hash(fingerprint),
                    "round_closes_at": round_.closes_at,
                    "round_closes_in_future": bool(round_.closes_at and round_.closes_at > timezone.now()),
                },
            )
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


@require_safe
def label_json(request, round_id):
    return label_page(request, round_id, as_json=True)
