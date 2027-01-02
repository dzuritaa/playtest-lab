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
from django.db.models import Count, Exists, Max, Q, Subquery
from django.http import Http404, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_safe

from . import operations as operations_lib
from .adapters import descriptor
from .cloud.policy import available, cloud_project, owned_studio
from .cohorts import cohort, reports_for, run_report, standard_aggregate_download
from .forms import DecisionForm, RoundFilterForm
from .models import PlaytestDecision, PlaytestProject, PlaytestRound
from .permissions import can_configure, can_review, is_operator
from .policy import limits
from .privacy import private
from .queries import lab_rounds, lab_runs, project_for
from .summaries import available_runs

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


def _operator_name():
    return getattr(settings, "PLAYTESTS_OPERATOR_NAME", "Playtest Lab operator")


def draw(request, template, context, *, status=200):
    return render(
        request,
        template,
        {
            **context,
            "nav_active": "playtests",
            "local_only": settings.PLAYTESTS_LOCAL_ONLY,
            "operator_name": _operator_name(),
        },
        status=status,
    )


def round_for(lab, round_id):
    return get_object_or_404(lab_rounds(lab), pk=round_id)


def runs_for(user, lab, round_):
    return lab_runs(user, lab).filter(round=round_).select_related("tester", "round__build")


COHORT_CACHE_SECONDS = 30


def cached_cohort(runs, round_, *, filters=None, total=None):
    """Shared bounded cohort cache keyed by round, version, count, latest receipt and filters."""
    adapter = round_.build.adapter
    if total is None:
        stats = runs.aggregate(total=Count("pk"), latest=Max("last_received_at"))
        total = stats["total"]
        latest = stats["latest"]
    else:
        latest = runs.aggregate(latest=Max("last_received_at"))["latest"] if total else None
    active_filters = {key: value for key, value in (filters or {}).items() if value}
    key_data = [
        str(round_.build.project_id),
        str(round_.pk),
        descriptor(adapter).summary_version,
        total,
        latest.isoformat() if latest is not None else None,
        active_filters,
        limits(),
    ]
    key = "playtest-cohort:v3:" + hashlib.sha256(json.dumps(key_data, sort_keys=True, default=str).encode()).hexdigest()
    summary = cache.get(key)
    if summary is None:
        summary = cohort(
            runs,
            adapter,
            total=total,
            checkpoints=round_.build.telemetry_definition.get("checkpoints"),
        )
        cache.set(key, summary, COHORT_CACHE_SECONDS)
    return summary


def filter_scope(user, lab, round_, filters):
    runs = runs_for(user, lab, round_)
    if filters.get("tester"):
        get_object_or_404(round_.testers.all(), client_id=filters["tester"])
        runs = runs.filter(tester__client_id=filters["tester"])
    return runs


def summary_filter_exclusions(user, lab, round_, filters, *, scope=None):
    if not any(filters.get(field.name) for field in descriptor(round_.build.adapter).filter_fields):
        return 0
    if scope is None:
        scope = filter_scope(user, lab, round_, filters)
    version = descriptor(round_.build.adapter).summary_version
    available = Q(summary_version=version, rebuild_failed_at__isnull=True) & ~Q(summary={})
    return scope.aggregate(excluded=Count("pk", filter=~available))["excluded"]


def filtered_runs(user, lab, round_, filters, *, scope=None):
    runs = filter_scope(user, lab, round_, filters) if scope is None else scope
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


def filters_for(request, adapter="standard-1"):
    form = RoundFilterForm(request.GET, adapter=adapter)
    return form if form.is_valid() else None


@private
@require_safe
def index(request):
    projects = PlaytestProject.objects.visible_to(request.user).select_related("project__studio")
    if settings.PLAYTESTS_CLOUD_ENABLED:
        projects = projects.select_related("ingestion_budget")
    page = page_of(projects, request.GET.get("page"), 25)
    account = owned_studio(request)
    if settings.PLAYTESTS_CLOUD_ENABLED:
        today = timezone.now().date()
        for lab in page.object_list:
            if hasattr(lab, "ingestion_budget"):
                lab.limits = limits(lab)
                lab.current_day = lab.ingestion_budget.quota_day == today
    return draw(
        request,
        "playtests/index.html",
        {
            "projects": page,
            "account": account,
            "max_projects": settings.PLAYTESTS_CLOUD_MAX_PROJECTS,
            "operator": is_operator(request.user),
            "next_page": page_link(request, "page", page.next_page_number()) if page.has_next() else None,
            "previous_page": page_link(request, "page", page.previous_page_number()) if page.has_previous() else None,
        },
    )


def _first_playtest_guide(user, lab, builds, *, has_any_rounds, configurable, operator_name, self_service=False):
    standard_build = next((build for build in builds if build.adapter == "standard-1"), None)
    if has_any_rounds and standard_build is None:
        return None
    has_build = standard_build is not None
    latest_round = None
    has_open_round = False
    has_run = False
    has_open_human = False
    pending_human = None
    if has_build and has_any_rounds:
        standard_rounds = PlaytestRound.objects.filter(build__project=lab, build__adapter="standard-1")
        annotations = {
            "latest_round": Subquery(standard_rounds.order_by("-created_at", "-pk").values("pk")[:1]),
            "has_open_round": Exists(standard_rounds.filter(opened_at__isnull=False)),
            "has_run": Exists(lab_runs(user, lab).filter(round__build__adapter="standard-1")),
        }
        if not settings.PLAYTESTS_LOCAL_ONLY:
            annotations["has_open_human"] = Exists(standard_rounds.filter(is_test=False, opened_at__isnull=False))
            annotations["pending_human"] = Subquery(
                standard_rounds.filter(is_test=False, opened_at__isnull=True, collection_revoked_at__isnull=True)
                .order_by("-created_at", "-pk")
                .values("pk")[:1]
            )
        state = PlaytestProject.objects.filter(pk=lab.pk).annotate(**annotations).values(*annotations).first() or {}
        latest_round = state.get("latest_round")
        has_open_round = bool(latest_round and state.get("has_open_round"))
        has_run = bool(latest_round and state.get("has_run"))
        has_open_human = bool(has_run and state.get("has_open_human"))
        pending_human = state.get("pending_human") if has_run and not has_open_human else None
    has_round = latest_round is not None
    status_labels = {
        "done": _("Done"),
        "current": _("Next step"),
        "pending": _("Pending"),
    }

    def step(
        title,
        description,
        *,
        done,
        current,
        action_url=None,
        action_label=None,
        link_url=None,
        link_label=None,
    ):
        status = "done" if done else ("current" if current else "pending")
        return {
            "title": title,
            "description": description,
            "status": status,
            "status_label": status_labels[status],
            "action_url": action_url if (configurable and status == "current") else None,
            "action_label": action_label if (configurable and status == "current") else None,
            "link_url": link_url if (configurable and status == "done") else None,
            "link_label": link_label if (configurable and status == "done") else None,
            "needs_maintainer": (not configurable) and status == "current",
        }

    connect_url = reverse("playtests:connect", args=[lab.pk, latest_round]) if latest_round else None
    steps = [
        step(
            _("Configure a build with checkpoints"),
            _(
                "Select Prepare sample test (Unity / Godot) to set up the sample build and round together, or define your own checkpoints."
            ),
            done=has_build,
            current=not has_build,
            action_url=reverse("playtests:new_build", args=[lab.pk]),
            action_label=_("Configure a new build"),
        ),
        step(
            _("Create a synthetic test round"),
            _(
                "Write your design question and pick a duration. New rounds default to synthetic tests so you can check the setup first."
            ),
            done=has_round,
            current=has_build and not has_round,
            action_url=reverse("playtests:new_round", args=[lab.pk, standard_build.pk]) if standard_build else None,
            action_label=_("Create a synthetic test round"),
        ),
        step(
            _("Open the round"),
            _("Check the public data label, then open the test round to enable uploads."),
            done=has_run or has_open_round,
            current=has_round and not has_open_round and not has_run,
            action_url=connect_url,
            action_label=_("Open connection and configuration"),
            link_url=connect_url,
            link_label=_("Connection and configuration"),
        ),
        step(
            _("Connect your game and see the first run"),
            _(
                "Download the final configuration, follow the Unity or Godot instructions and check that your first run arrives."
            ),
            done=has_run,
            current=has_open_round and not has_run,
            action_url=connect_url,
            action_label=_("Open connection and configuration"),
        ),
    ]
    if not settings.PLAYTESTS_LOCAL_ONLY:
        steps.append(
            step(
                _("Open a round for human playtesters")
                if self_service
                else _("Ask the operator to open a round for human playtesters"),
                _("Review the data label, confirm consent and enable uploads when the game is ready.")
                if self_service
                else (
                    _("A paused human round is ready. Ask %(operator)s to review and open it.")
                    if pending_human
                    else _(
                        "When your synthetic test works, create a round for human playtesters. %(operator)s reviews and opens it."
                    )
                )
                % {"operator": operator_name},
                done=has_open_human,
                current=has_run and not has_open_human,
                action_url=(
                    reverse("playtests:connect", args=[lab.pk, pending_human])
                    if pending_human
                    else (
                        reverse("playtests:new_round", args=[lab.pk, standard_build.pk], query={"players": 1})
                        if standard_build
                        else None
                    )
                ),
                action_label=(
                    _("Open human round connection") if pending_human else _("Create a round for human playtesters")
                ),
            )
        )
    return {
        "collapsed": has_round or has_any_rounds,
        "has_build": has_build,
        "has_round": has_round,
        "has_run": has_run,
        "completed": sum(1 for item in steps if item["status"] == "done"),
        "total": len(steps),
        "steps": steps,
    }


@private
@require_safe
def project(request, project_id):
    lab = project_for(request.user, project_id)
    selected = request.GET.get("build", "")
    selected_build_obj = None
    all_rounds = lab_rounds(lab)
    rounds = all_rounds
    if selected:
        selected_build_obj = get_object_or_404(lab.builds.all(), pk=selected) if _uuid(selected) else None
        if selected_build_obj is None:
            return HttpResponseBadRequest(_("Invalid build."))
        rounds = rounds.filter(build=selected_build_obj)
    destination = request.GET.get("round", "")
    if destination:
        if not _uuid(destination):
            return HttpResponseBadRequest(_("Invalid round."))
        round_ = get_object_or_404(rounds, pk=destination)
        return redirect("playtests:review_round", project_id=lab.pk, round_id=round_.pk)
    builds = list(lab.builds.only("project_id", "label", "adapter"))
    rounds = rounds.defer("label_canonical", "build__telemetry_definition").order_by("-created_at", "-pk")
    page = page_of(rounds, request.GET.get("page"))
    # Count unexpired runs only for the visible page, after pagination.
    page_ids = [item.pk for item in page.object_list]
    counts = dict(
        lab_runs(request.user, lab)
        .filter(round_id__in=page_ids)
        .values("round_id")
        .annotate(total=Count("pk"))
        .values_list("round_id", "total")
    )
    for item in page.object_list:
        item.run_count = counts.get(item.pk, 0)
    configurable = can_configure(request.user, lab)
    has_any_rounds = all_rounds.exists() if selected else page.paginator.count > 0
    guide = _first_playtest_guide(
        request.user,
        lab,
        builds,
        has_any_rounds=has_any_rounds,
        configurable=configurable,
        operator_name=_operator_name(),
        self_service=configurable and available(request) and cloud_project(lab),
    )
    return draw(
        request,
        "playtests/project.html",
        {
            "lab": lab,
            "builds": builds,
            "selected_build": selected,
            "selected_build_obj": selected_build_obj,
            "rounds": page,
            "next_page": page_link(request, "page", page.next_page_number()) if page.has_next() else None,
            "previous_page": page_link(request, "page", page.previous_page_number()) if page.has_previous() else None,
            "can_configure": configurable,
            "guide": guide,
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
    fragment = request.headers.get("HX-Request") == "true" and request.headers.get("HX-Target") == "lab-round-content"
    rounds = (
        lab_rounds(lab).defer("label_canonical")
        if fragment
        else lab_rounds(lab).select_related("invitation").defer("invitation__cover", "label_canonical")
    )
    round_ = get_object_or_404(rounds, pk=round_id)
    reviewer = can_review(request.user, lab)
    decision_form = None
    if request.method == "POST" or request.GET.get("decision") == "new":
        if not reviewer:
            return HttpResponseForbidden(_("You do not have permission to record decisions for this game."))
        initial = None
        if request.method != "POST":
            evidence_run = request.GET.get("evidence_run", "").strip()
            if evidence_run.isdigit():
                run_pk = int(evidence_run)
                if runs_for(request.user, lab, round_).filter(pk=run_pk).exists():
                    initial = {"evidence_run": run_pk}
        decision_form = DecisionForm(
            request.POST if request.method == "POST" else None,
            initial=initial,
            round_=round_,
            user=request.user,
        )
        if (
            not decision_form.is_bound
            and request.headers.get("HX-Request") == "true"
            and request.headers.get("HX-Target") == "lab-new-decision"
        ):
            return draw(
                request,
                "playtests/_new_decision.html",
                {"lab": lab, "round": round_, "decision_form": decision_form},
            )
        if decision_form.is_bound and decision_form.is_valid():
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
    scope = filter_scope(request.user, lab, round_, form.cleaned_data)
    runs = filtered_runs(request.user, lab, round_, form.cleaned_data, scope=scope)
    page = page_of(runs, request.GET.get("page"))
    # Access has already been checked; no individual evidence or identifiers are cached.
    summary = cached_cohort(runs, round_, filters=form.cleaned_data, total=page.paginator.count)
    excluded = summary_filter_exclusions(request.user, lab, round_, form.cleaned_data, scope=scope)
    page.object_list = list(reports_for(page.object_list, round_.build.adapter))
    notes = notes_next = notes_previous = None
    if not fragment:
        notes = page_of(
            PlaytestDecision.objects.filter(round=round_).select_related(
                "evidence_run", "follow_up_build", "follow_up_round"
            ),
            request.GET.get("notes_page"),
            20,
        )
        now = timezone.now()
        for note in notes:
            note.evidence_available = bool(note.evidence_run_id and note.evidence_run.expires_at > now)
        notes_next = page_link(request, "notes_page", notes.next_page_number()) if notes.has_next() else None
        notes_previous = (
            page_link(request, "notes_page", notes.previous_page_number()) if notes.has_previous() else None
        )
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
        "can_configure": can_configure(request.user, lab),
        "notes": notes,
        "decision_form": decision_form,
        "next_page": page_link(request, "page", page.next_page_number()) if page.has_next() else None,
        "previous_page": page_link(request, "page", page.previous_page_number()) if page.has_previous() else None,
        "notes_next": notes_next,
        "notes_previous": notes_previous,
    }
    return draw(
        request,
        "playtests/_round_content.html" if fragment else "playtests/round.html",
        context,
        status=400 if request.method == "POST" else 200,
    )


@private
@require_http_methods(["GET", "HEAD", "POST"])
def edit_decision(request, project_id, round_id, decision_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    if not can_review(request.user, lab):
        return HttpResponseForbidden(_("You do not have permission to record decisions for this game."))
    note = get_object_or_404(PlaytestDecision.objects.filter(round=round_), pk=decision_id)
    form = DecisionForm(
        request.POST if request.method == "POST" else None, instance=note, round_=round_, user=request.user
    )
    if request.method == "POST" and form.is_valid():
        decision = form.save(commit=False)
        try:
            decision.save()
        except ValidationError:
            form.add_error(None, _("The evidence or follow-up is no longer available. Check your selection."))
        else:
            return redirect(reverse("playtests:review_round", args=[lab.pk, round_.pk]) + f"#decision-{decision.pk}")
    return draw(
        request,
        "playtests/decision_form.html",
        {"lab": lab, "round": round_, "note": note, "form": form},
        status=400 if request.method == "POST" else 200,
    )


@private
@require_safe
def run_detail(request, project_id, round_id, run_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    run = get_object_or_404(runs_for(request.user, lab, round_), pk=run_id)
    events = run.events.order_by("sequence")
    report = run_report(run)
    page = page_of(events.select_related("session"), request.GET.get("page"))
    context = {
        "lab": lab,
        "round": round_,
        "adapter": descriptor(round_.build.adapter),
        "run": run,
        "report": report,
        "events": page,
        "comments": run.comments.all(),
        "can_review": can_review(request.user, lab),
        "related_runs": runs_for(request.user, lab, round_)
        .filter(tester=run.tester)
        .select_related(None)
        .only("pk")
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
def round_aggregates(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    if round_.build.adapter != "standard-1":
        raise Http404
    if request.GET:
        return HttpResponseBadRequest(_("Aggregate downloads require an unfiltered round."))
    summary = cached_cohort(filtered_runs(request.user, lab, round_, {}), round_)
    response = JsonResponse(
        {
            "report_version": "1.0",
            "scope": "aggregate_only",
            "adapter": round_.build.adapter,
            "is_test": round_.is_test,
            "summary": standard_aggregate_download(summary),
        }
    )
    response["Content-Disposition"] = 'attachment; filename="playtest-aggregates.json"'
    return response


@private
@require_safe
def round_export(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    form = filters_for(request, round_.build.adapter)
    if form is None:
        return HttpResponseBadRequest(_("Invalid filter."))
    scope = filter_scope(request.user, lab, round_, form.cleaned_data)
    runs = filtered_runs(request.user, lab, round_, form.cleaned_data, scope=scope)
    # Freeze the upper insertion bound before aggregation, without materializing ids.
    last_pk = runs.aggregate(last=Max("pk"))["last"]
    runs = runs.filter(pk__lte=last_pk) if last_pk is not None else runs.none()
    summary = cohort(runs, round_.build.adapter, checkpoints=round_.build.telemetry_definition.get("checkpoints"))
    summary["summary_filter_exclusions"] = summary_filter_exclusions(
        request.user, lab, round_, form.cleaned_data, scope=scope
    )
    reports = reports_for(runs, round_.build.adapter, stream=True)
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
    report = run_report(run)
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
        return HttpResponseForbidden(_("Only %(operator)s can view this diagnostic.") % {"operator": _operator_name()})
    try:
        return JsonResponse(operations_lib.snapshot())
    except Exception as exc:
        # Exception text can hold SQL or values; the type is enough to diagnose.
        logger.error("playtest_status_unavailable type=%s", type(exc).__name__)
        return JsonResponse({"error": "playtest_status_unavailable"}, status=503)
