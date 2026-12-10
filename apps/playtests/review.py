"""Private HTML review interface: projects, rounds, runs and their streamed exports."""

import hashlib
import json
import logging
import uuid

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Max, Q
from django.http import Http404, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_safe

from . import operations as operations_lib
from .adapters import LEGACY_DEFAULT, descriptor
from .forms import DecisionForm, RoundFilterForm
from .models import PlaytestDecision, PlaytestProject, PlaytestRun
from .permissions import can_review, is_operator
from .policy import limits
from .privacy import private
from .queries import lab_rounds, project_for
from .reporting import cohort_for
from .summaries import available_runs, observed_summary

logger = logging.getLogger(__name__)


def page_of(items, value, size=None):
    size = min(size or limits()["page_size"], limits()["max_page_size"])
    try:
        return Paginator(items, size).page(value or 1)
    except (EmptyPage, PageNotAnInteger):
        raise Http404 from None


def page_link(request, parameter, value):
    query = request.GET.copy()
    query[parameter] = value
    return "?" + query.urlencode()


def draw(request, template, context, *, status=200):
    return render(
        request,
        template,
        {
            **context,
            "nav_active": "playtests",
            "operator_name": getattr(settings, "PLAYTESTS_OPERATOR_NAME", "Playtest Lab operator"),
        },
        status=status,
    )


def round_for(lab, round_id):
    return get_object_or_404(lab_rounds(lab), pk=round_id)


def runs_for(user, lab, round_):
    return (
        PlaytestRun.objects.visible_to(user).filter(project=lab, round=round_).select_related("tester", "round__build")
    )


def decorate(report, run):
    report.update(
        id=run.pk,
        tester_id=str(run.tester.client_id),
        tester_label=_("Tester %(id)s") % {"id": str(run.tester.client_id)[:8]},
        first_received_at=run.first_received_at,
        expires_at=run.expires_at,
        last_received_at=run.last_received_at,
    )
    return report


COHORT_CACHE_SECONDS = 30


def filter_scope(user, lab, round_, filters):
    runs = runs_for(user, lab, round_)
    if filters.get("tester"):
        get_object_or_404(round_.testers.all(), client_id=filters["tester"])
        runs = runs.filter(tester__client_id=filters["tester"])
    return runs


def summary_filter_exclusions(user, lab, round_, filters):
    if not any(filters.get(field.name) for field in descriptor(round_.build.adapter).filter_fields):
        return 0
    scope = filter_scope(user, lab, round_, filters)
    return scope.count() - available_runs(scope, round_.build.adapter).count()


def filtered_runs(user, lab, round_, filters):
    runs = filter_scope(user, lab, round_, filters)
    if any(filters.get(field.name) for field in descriptor(round_.build.adapter).filter_fields):
        runs = available_runs(runs, round_.build.adapter)
    for field in descriptor(round_.build.adapter).filter_fields:
        value = filters.get(field.name)
        if value:
            key = "summary__" + field.summary_key
            if value == "unknown":
                runs = runs.filter(Q(**{key: None}) | ~Q(**{key + "__isnull": False}))
            else:
                runs = runs.filter(**{key: value})
    return runs.order_by("-first_received_at", "-pk")


def cohort(runs, adapter, *, total=None, checkpoints=None):
    limit = limits()["cohort_limit"]
    # Aggregation is an explicit bounded sample; pagination/exports still span all runs.
    reports = [decorate(observed_summary(run), run) for run in runs[:limit]]
    observations = [report for report in reports if not report.get("summary_unavailable")]
    summary = cohort_for(adapter, observations)
    if checkpoints is not None:
        observed = {row["name"]: row["runs"] for row in summary.get("checkpoints", [])}
        summary["checkpoints"] = [{"name": name, "runs": observed.get(name, 0)} for name in checkpoints]
    total = runs.count() if total is None else total
    unavailable = (
        (len(reports) - len(observations)) if total == len(reports) else total - available_runs(runs, adapter).count()
    )
    summary.update(
        runs=len(reports),
        testers=len({report["tester_id"] for report in reports}),
        observed_runs=len(observations),
        summary_unavailable=unavailable,
        total_runs=total,
        truncated=total > limit,
        aggregation_limit=limit,
    )
    return summary


def filters_for(request, adapter=LEGACY_DEFAULT):
    form = RoundFilterForm(request.GET, adapter=adapter)
    return form if form.is_valid() else None


@private
@require_safe
def index(request):
    projects = PlaytestProject.objects.visible_to(request.user).select_related("project__studio")
    page = page_of(projects, request.GET.get("page"), 25)
    return draw(
        request,
        "playtests/index.html",
        {
            "projects": page,
            "operator": is_operator(request.user),
            "next_page": page_link(request, "page", page.next_page_number()) if page.has_next() else None,
            "previous_page": page_link(request, "page", page.previous_page_number()) if page.has_previous() else None,
        },
    )


@private
@require_safe
def project(request, project_id):
    lab = project_for(request.user, project_id)
    selected = request.GET.get("build", "")
    rounds = lab_rounds(lab)
    if selected:
        build = get_object_or_404(lab.builds.all(), pk=selected) if _uuid(selected) else None
        if build is None:
            return HttpResponseBadRequest(_("Invalid build."))
        rounds = rounds.filter(build=build)
    destination = request.GET.get("round", "")
    if destination:
        if not _uuid(destination):
            return HttpResponseBadRequest(_("Invalid round."))
        round_ = get_object_or_404(rounds, pk=destination)
        return redirect("playtests:review_round", project_id=lab.pk, round_id=round_.pk)
    page = page_of(rounds.order_by("-created_at", "-pk"), request.GET.get("page"))
    return draw(
        request,
        "playtests/project.html",
        {
            "lab": lab,
            "builds": lab.builds.all(),
            "selected_build": selected,
            "rounds": page,
            "next_page": page_link(request, "page", page.next_page_number()) if page.has_next() else None,
            "previous_page": page_link(request, "page", page.previous_page_number()) if page.has_previous() else None,
            "operator": is_operator(request.user),
        },
    )


def _uuid(value):
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


@private
@require_http_methods(["GET", "HEAD", "POST"])
def round_detail(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    reviewer = can_review(request.user, lab)
    decision_form = None
    if request.method == "POST":
        if not reviewer:
            return HttpResponseForbidden(_("You do not have permission to record decisions for this game."))
        decision_form = DecisionForm(request.POST, round_=round_, user=request.user)
        if decision_form.is_valid():
            decision = decision_form.save(commit=False)
            decision.created_by = request.user
            try:
                decision.save()
            except ValidationError:
                decision_form.add_error(
                    None, _("The evidence or follow-up is no longer available. Check your selection.")
                )
            else:
                return redirect(reverse("playtests:review_round", args=[lab.pk, round_.pk]) + "#decisions")
    form = filters_for(request, round_.build.adapter)
    if form is None:
        return HttpResponseBadRequest(_("Invalid filter."))
    runs = filtered_runs(request.user, lab, round_, form.cleaned_data)
    page = page_of(runs, request.GET.get("page"))
    # Access has already been checked; no individual evidence or identifiers are cached.
    key_data = [
        str(lab.pk),
        str(round_.pk),
        descriptor(round_.build.adapter).summary_version,
        form.cleaned_data,
        limits(),
    ]
    key = "playtest-cohort:" + hashlib.sha256(json.dumps(key_data, sort_keys=True, default=str).encode()).hexdigest()
    summary = cache.get(key)
    if summary is None:
        summary = cohort(
            runs,
            round_.build.adapter,
            total=page.paginator.count,
            checkpoints=round_.build.telemetry_definition.get("checkpoints"),
        )
        cache.set(key, summary, COHORT_CACHE_SECONDS)
    excluded = summary_filter_exclusions(request.user, lab, round_, form.cleaned_data)
    page.object_list = [decorate(observed_summary(run), run) for run in page.object_list]
    notes = page_of(
        PlaytestDecision.objects.filter(round=round_).select_related(
            "evidence_run", "follow_up_build", "follow_up_round"
        ),
        request.GET.get("notes_page"),
        20,
    )
    for note in notes:
        note.evidence_available = bool(note.evidence_run_id and note.evidence_run.expires_at > timezone.now())
    context = {
        "lab": lab,
        "round": round_,
        "adapter": descriptor(round_.build.adapter),
        "summary": summary,
        "summary_filter_exclusions": excluded,
        "runs": page,
        "filter_form": form,
        "tester_filter": form.cleaned_data.get("tester"),
        "query": request.GET.urlencode(),
        "can_review": reviewer,
        "notes": notes,
        "decision_form": decision_form
        if decision_form is not None
        else (DecisionForm(round_=round_, user=request.user) if reviewer else None),
        "next_page": page_link(request, "page", page.next_page_number()) if page.has_next() else None,
        "previous_page": page_link(request, "page", page.previous_page_number()) if page.has_previous() else None,
        "notes_next": page_link(request, "notes_page", notes.next_page_number()) if notes.has_next() else None,
        "notes_previous": page_link(request, "notes_page", notes.previous_page_number())
        if notes.has_previous()
        else None,
    }
    fragment = request.headers.get("HX-Request") == "true" and request.headers.get("HX-Target") == "lab-round-content"
    return draw(
        request,
        "playtests/_round_content.html" if fragment else "playtests/round.html",
        context,
        status=400 if request.method == "POST" else 200,
    )


@private
@require_safe
def run_detail(request, project_id, round_id, run_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    run = get_object_or_404(runs_for(request.user, lab, round_), pk=run_id)
    events = run.events.order_by("sequence")
    report = decorate(observed_summary(run), run)
    page = page_of(events.select_related("session"), request.GET.get("page"))
    context = {
        "lab": lab,
        "round": round_,
        "adapter": descriptor(round_.build.adapter),
        "run": run,
        "report": report,
        "events": page,
        "comments": run.comments.all(),
        "related_runs": runs_for(request.user, lab, round_)
        .filter(tester=run.tester)
        .exclude(pk=run.pk)
        .order_by("pk")[:20],
        "next_page": page_link(request, "page", page.next_page_number()) if page.has_next() else None,
        "previous_page": page_link(request, "page", page.previous_page_number()) if page.has_previous() else None,
    }
    fragment = request.headers.get("HX-Request") == "true" and request.headers.get("HX-Target") == "lab-timeline"
    return draw(request, "playtests/_timeline.html" if fragment else "playtests/run.html", context)


def stream_json_array(metadata, key, items):
    """Encode one row at a time, preserving the existing JSON object shape."""
    encoder = DjangoJSONEncoder(ensure_ascii=False)
    yield encoder.encode(metadata)[:-1] + "," + json.dumps(key) + ":["
    separator = ""
    for item in items:
        yield separator + encoder.encode(item)
        separator = ","
    yield "]}"


@private
@require_safe
def round_export(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    form = filters_for(request, round_.build.adapter)
    if form is None:
        return HttpResponseBadRequest(_("Invalid filter."))
    runs = filtered_runs(request.user, lab, round_, form.cleaned_data)
    # Freeze the upper insertion bound before aggregation, without materializing ids.
    last_pk = runs.aggregate(last=Max("pk"))["last"]
    runs = runs.filter(pk__lte=last_pk) if last_pk is not None else runs.none()
    summary = cohort(runs, round_.build.adapter, checkpoints=round_.build.telemetry_definition.get("checkpoints"))
    summary["summary_filter_exclusions"] = summary_filter_exclusions(request.user, lab, round_, form.cleaned_data)
    reports = (decorate(observed_summary(run), run) for run in runs.iterator(chunk_size=100))
    metadata = {
        "report_version": "1.0",
        "project_id": str(lab.pk),
        "round_id": str(round_.pk),
        "build_id": str(round_.build_id),
        "adapter": round_.build.adapter,
        "is_test": round_.is_test,
        "telemetry_definition": round_.build.telemetry_definition,
        "filters": form.cleaned_data,
        "summary": summary,
        "scope": "unexpired_received_observations",
        "generated_at": timezone.now(),
    }
    response = StreamingHttpResponse(stream_json_array(metadata, "runs", reports), content_type="application/json")
    response["Content-Disposition"] = f'attachment; filename="playtest-round-{round_.pk}.json"'
    return response


@private
@require_safe
def run_export(request, project_id, round_id, run_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    run = get_object_or_404(runs_for(request.user, lab, round_), pk=run_id)
    report = decorate(observed_summary(run), run)
    events = (
        {"session_id": str(session_id), "event": payload}
        for session_id, payload in run.events.order_by("sequence")
        .values_list("session__client_id", "payload")
        .iterator(chunk_size=1000)
    )
    metadata = {
        "report_version": "1.0",
        "project_id": str(lab.pk),
        "round_id": str(round_.pk),
        "build_id": str(round_.build_id),
        "adapter": round_.build.adapter,
        "is_test": round_.is_test,
        "telemetry_definition": round_.build.telemetry_definition,
        "run_id": str(run.client_id),
        "summary": report,
        "comments": list(run.comments.values_list("text", flat=True)),
        "expires_at": run.expires_at,
        "scope": "unexpired_received_observations",
    }
    response = StreamingHttpResponse(stream_json_array(metadata, "events", events), content_type="application/json")
    response["Content-Disposition"] = f'attachment; filename="playtest-run-{run.pk}.json"'
    return response


@private
@require_safe
def operations(request):
    if not is_operator(request.user):
        return HttpResponseForbidden(
            _("Only %(operator)s can view this diagnostic.")
            % {"operator": getattr(settings, "PLAYTESTS_OPERATOR_NAME", "Playtest Lab operator")}
        )
    try:
        return JsonResponse(operations_lib.snapshot())
    except Exception as exc:
        # Exception text can hold SQL or values; the type is enough to diagnose.
        logger.error("playtest_status_unavailable type=%s", type(exc).__name__)
        return JsonResponse({"error": "playtest_status_unavailable"}, status=503)
