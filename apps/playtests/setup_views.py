"""Operator setup and project-scoped configuration downloads for standard telemetry."""

from datetime import timedelta
import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_safe

from playtest_lab.definitions import DEFAULT_DEFINITION
from playtest_lab.label import canonical_bytes, label_sha256, short_hash

from .collection import retention_blocked
from .configuration import client_configuration, create_build, create_game, create_round, round_label, set_collection
from .models import PlaytestRound, PlaytestRun
from .permissions import can_configure, is_operator
from .privacy import private
from .queries import lab_rounds, project_for
from .review import draw
from .setup_forms import EventFieldFormSet, GameForm, StandardBuildForm, StandardRoundForm, definition_from_forms
from .views import private_json

logger = logging.getLogger(__name__)


def denied():
    return HttpResponseForbidden(_("Only a project maintainer or an operator can configure collection."))


@private
@require_http_methods(["GET", "POST"])
def new_game(request):
    if not is_operator(request.user):
        return denied()
    form = GameForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        lab = create_game(
            form.cleaned_data["title"],
            studio=form.cleaned_data.get("studio"),
            studio_name=form.cleaned_data["studio_name"],
        )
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
    if not can_configure(request.user, lab):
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
                build = create_build(
                    lab,
                    definition,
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
    if not can_configure(request.user, lab):
        return denied()
    build = get_object_or_404(lab.builds, pk=build_id, adapter="standard-1")
    form = StandardRoundForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            round_ = create_round(
                build,
                label=form.cleaned_data["label"],
                question=form.cleaned_data["question"],
                closes_at=timezone.now() + timedelta(days=form.cleaned_data["days"]),
                browser_origin=form.cleaned_data["browser_origin"],
                is_test=not form.cleaned_data["human_playtest"],
                comments_enabled=form.cleaned_data["comments_enabled"],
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


def connection_checks(round_, *, latest, operator, can_open):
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
    if round_.collection_revoked_at or round_.status == "closed":
        round_ok, round_hint = False, _("This round is closed. Create another round to collect again.")
    elif round_.opened_at and not round_.collection_paused:
        round_ok, round_hint = True, ""
    elif can_open:
        round_ok, round_hint = False, _("Select Open round and enable uploads below.")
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
                "Start the Unity example, accept sharing and complete the tutorial. This list updates by itself."
            ),
        }
    )
    return checks


@private
@require_http_methods(["GET", "POST"])
def connect(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = get_object_or_404(lab_rounds(lab), pk=round_id, build__adapter="standard-1")
    error = None
    if request.method == "POST":
        action = request.POST.get("action")
        if not can_configure(request.user, lab):
            return denied()
        if action == "open" and not round_.is_test and not is_operator(request.user):
            # Real players see the operator on the frozen label: the operator opens human rounds.
            return HttpResponseForbidden(_("An operator opens or resumes rounds for human playtesters."))
        try:
            set_collection(round_, action)
        except ValidationError as exc:
            error = exc
        else:
            # Who changed collection on a shared server; identifiers only, no player data.
            logger.info("playtest_collection_changed action=%s round=%s user=%s", action, round_.pk, request.user.pk)
            return redirect("playtests:connect", project_id=lab.pk, round_id=round_.pk)
    latest = PlaytestRun.objects.visible_to(request.user).filter(round=round_).order_by("-last_received_at").first()
    operator = is_operator(request.user)
    can_open = can_configure(request.user, lab) and (round_.is_test or operator)
    checks = connection_checks(round_, latest=latest, operator=operator, can_open=can_open)
    return draw(
        request,
        "playtests/setup/connect.html",
        {
            "lab": lab,
            "round": round_,
            "latest": latest,
            "round_label_sha256": round_.label_sha256
            or (label_sha256(round_label(round_)) if round_.closes_at else None),
            "can_configure": can_configure(request.user, lab),
            "can_open": can_open,
            "checks": checks,
            "accepting": all(check["ok"] for check in checks[:-1]),
            "ready": all(check["ok"] for check in checks),
            "polled": request.headers.get("HX-Request") == "true",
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
            {"label": label, "label_sha256": fingerprint, "short_hash": short_hash(fingerprint)},
        )
    response["Cache-Control"] = "no-store"
    response["X-Robots-Tag"] = "noindex"
    return response


@require_safe
def label_json(request, round_id):
    return label_page(request, round_id, as_json=True)
