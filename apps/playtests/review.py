"""Private E5 review UI. Configuration JSON routes keep their E2 contract."""
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ValidationError
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db.models import Max
from django.http import Http404, HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_http_methods, require_safe

from .forms import DecisionForm, RoundFilterForm
from .models import PlaytestDecision, PlaytestEvent, PlaytestRun
from .permissions import can_review, is_active_user, is_operator
from .reporting import cohort_for, summarize_for
from .summaries import observed_summary
from .views import lab_rounds, project_for


def private(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not is_active_user(request.user):
            # Never place private tester/run query parameters in the login URL.
            response = redirect_to_login(reverse("playtests:index"))
        else:
            try:
                response = view(request, *args, **kwargs)
            except Http404:
                response = HttpResponse("Este recurso no está disponible.", status=404)
        response["Cache-Control"] = "private, no-store"
        response["X-Robots-Tag"] = "noindex, nofollow"
        response["Referrer-Policy"] = "same-origin"
        patch_vary_headers(response, ("HX-Request", "HX-Target", "Cookie"))
        return response
    return wrapped


def page_of(items, value, size=50):
    try:
        return Paginator(items, size).page(value or 1)
    except (EmptyPage, PageNotAnInteger):
        raise Http404 from None


def page_link(request, parameter, value):
    query = request.GET.copy()
    query[parameter] = value
    return "?" + query.urlencode()


def draw(request, template, context, *, status=200):
    return render(request, template, {**context, "nav_active": "playtests", "ga4_measurement_id": ""}, status=status)


def round_for(lab, round_id):
    return get_object_or_404(lab_rounds(lab), pk=round_id)


def runs_for(user, lab, round_):
    return PlaytestRun.objects.visible_to(user).filter(project=lab, round=round_).select_related("tester", "round__build").annotate(last_received=Max("receipts__received_at"))


def decorate(report, run):
    report.update(id=run.pk, tester_id=str(run.tester.client_id), tester_label="Tester " + str(run.tester.client_id)[:8],
                  first_received_at=run.first_received_at, expires_at=run.expires_at, last_received_at=run.last_received)
    return report


def cohort(user, lab, round_, filters):
    runs = runs_for(user, lab, round_)
    if filters.get("tester"):
        get_object_or_404(round_.testers.all(), client_id=filters["tester"])
        runs = runs.filter(tester__client_id=filters["tester"])
    reports = [decorate(observed_summary(run), run) for run in runs.order_by("-first_received_at", "-pk")]
    difficulty = filters.get("difficulty")
    if difficulty:
        wanted = None if difficulty == "unknown" else difficulty
        reports = [report for report in reports if report.get("difficulty") == wanted]
    return reports, cohort_for(round_.build.adapter, reports)


def filters_for(request, adapter="awakening-1"):
    form = RoundFilterForm(request.GET, adapter=adapter)
    return form if form.is_valid() else None


@private
@require_safe
def index(request):
    from .models import PlaytestProject
    projects = PlaytestProject.objects.visible_to(request.user).select_related("project__studio")
    page = page_of(projects, request.GET.get("page"), 25)
    return draw(request, "playtests/index.html", {"projects": page, "operator": is_operator(request.user),
                "next_page": page_link(request, "page", page.next_page_number()) if page.has_next() else None,
                "previous_page": page_link(request, "page", page.previous_page_number()) if page.has_previous() else None})


@private
@require_safe
def project(request, project_id):
    lab = project_for(request.user, project_id)
    selected = request.GET.get("build", "")
    rounds = lab_rounds(lab)
    if selected:
        build = get_object_or_404(lab.builds.all(), pk=selected) if _uuid(selected) else None
        if build is None: return HttpResponseBadRequest("Build no válida.")
        rounds = rounds.filter(build=build)
    destination = request.GET.get("round", "")
    if destination:
        if not _uuid(destination): return HttpResponseBadRequest("Ronda no válida.")
        round_ = get_object_or_404(rounds, pk=destination)
        return redirect("playtests:review_round", project_id=lab.pk, round_id=round_.pk)
    return draw(request, "playtests/project.html", {"lab": lab, "builds": lab.builds.all(), "selected_build": selected,
                "rounds": rounds.order_by("-created_at"), "operator": is_operator(request.user)})


def _uuid(value):
    import uuid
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
        if not reviewer: return HttpResponseForbidden("No tienes permiso para registrar decisiones en este juego.")
        decision_form = DecisionForm(request.POST, round_=round_, user=request.user)
        if decision_form.is_valid():
            decision = decision_form.save(commit=False)
            decision.created_by = request.user
            try:
                decision.save()
            except ValidationError:
                decision_form.add_error(None, "La evidencia o el seguimiento dejaron de estar disponibles. Revisa la selección.")
            else:
                return redirect(reverse("playtests:review_round", args=[lab.pk, round_.pk]) + "#decisiones")
    form = filters_for(request, round_.build.adapter)
    if form is None: return HttpResponseBadRequest("Filtro no válido.")
    reports, summary = cohort(request.user, lab, round_, form.cleaned_data)
    page = page_of(reports, request.GET.get("page"))
    notes = page_of(PlaytestDecision.objects.filter(round=round_).select_related("evidence_run", "follow_up_build", "follow_up_round"), request.GET.get("notes_page"), 20)
    for note in notes:
        note.evidence_available = bool(note.evidence_run_id and note.evidence_run.expires_at > timezone.now())
    context = {"lab": lab, "round": round_, "lane": round_.build.adapter == "laneheroes-1", "summary": summary, "runs": page, "filter_form": form,
               "tester_filter": form.cleaned_data.get("tester"), "query": request.GET.urlencode(),
               "can_review": reviewer, "notes": notes,
               "decision_form": decision_form if decision_form is not None else (DecisionForm(round_=round_, user=request.user) if reviewer else None),
               "next_page": page_link(request, "page", page.next_page_number()) if page.has_next() else None,
               "previous_page": page_link(request, "page", page.previous_page_number()) if page.has_previous() else None,
               "notes_next": page_link(request, "notes_page", notes.next_page_number()) if notes.has_next() else None,
               "notes_previous": page_link(request, "notes_page", notes.previous_page_number()) if notes.has_previous() else None}
    fragment = request.headers.get("HX-Request") == "true" and request.headers.get("HX-Target") == "lab-round-content"
    return draw(request, "playtests/_round_content.html" if fragment else "playtests/round.html", context, status=400 if request.method == "POST" else 200)


@private
@require_safe
def run_detail(request, project_id, round_id, run_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    run = get_object_or_404(runs_for(request.user, lab, round_), pk=run_id)
    events = run.events.order_by("sequence")
    report = decorate(observed_summary(run), run)
    page = page_of(events.select_related("session"), request.GET.get("page"))
    context = {"lab": lab, "round": round_, "lane": round_.build.adapter == "laneheroes-1", "run": run, "report": report, "events": page, "comments": run.comments.all(),
               "related_runs": runs_for(request.user, lab, round_).filter(tester=run.tester).exclude(pk=run.pk).order_by("pk")[:20],
               "next_page": page_link(request, "page", page.next_page_number()) if page.has_next() else None,
               "previous_page": page_link(request, "page", page.previous_page_number()) if page.has_previous() else None}
    fragment = request.headers.get("HX-Request") == "true" and request.headers.get("HX-Target") == "lab-timeline"
    return draw(request, "playtests/_timeline.html" if fragment else "playtests/run.html", context)


@private
@require_safe
def round_export(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    form = filters_for(request, round_.build.adapter)
    if form is None: return HttpResponseBadRequest("Filtro no válido.")
    reports, summary = cohort(request.user, lab, round_, form.cleaned_data)
    response = JsonResponse({"report_version": "1.0", "project_id": str(lab.pk), "round_id": str(round_.pk),
                "build_id": str(round_.build_id), "adapter": round_.build.adapter, "filters": form.cleaned_data, "summary": summary, "runs": reports,
                "scope": "unexpired_received_observations", "generated_at": timezone.now()})
    response["Content-Disposition"] = f'attachment; filename="playtest-round-{round_.pk}.json"'
    return response


@private
@require_safe
def run_export(request, project_id, round_id, run_id):
    lab = project_for(request.user, project_id)
    round_ = round_for(lab, round_id)
    run = get_object_or_404(runs_for(request.user, lab, round_), pk=run_id)
    events = list(run.events.select_related("session").order_by("sequence"))
    report = decorate(summarize_for(round_.build.adapter, ((str(event.session.client_id), event.payload) for event in events), run.coverage), run)
    response = JsonResponse({"report_version": "1.0", "project_id": str(lab.pk), "round_id": str(round_.pk), "build_id": str(round_.build_id), "adapter": round_.build.adapter,
                "run_id": str(run.client_id), "summary": report,
                "events": [{"session_id": str(event.session.client_id), "event": event.payload} for event in events],
                "comments": list(run.comments.values_list("text", flat=True)), "expires_at": run.expires_at,
                "scope": "unexpired_received_observations"})
    response["Content-Disposition"] = f'attachment; filename="playtest-run-{run.pk}.json"'
    return response


@private
@require_safe
def operations(request):
    if not is_operator(request.user):
        return HttpResponseForbidden("Solo el operador GTC puede consultar este diagnóstico.")
    from .operations import snapshot
    try:
        return JsonResponse(snapshot())
    except Exception:
        return JsonResponse({"error": "playtest_status_unavailable"}, status=503)
