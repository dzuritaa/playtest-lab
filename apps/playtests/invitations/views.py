from functools import partial, wraps
from urllib.parse import urlsplit
import uuid

from django.conf import settings
from django.db import transaction
from django.db.models import BooleanField, Case, Value, When
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_safe

from playtest_lab.client_config import validate_server_url

from .. import distribution
from ..configuration import round_label
from ..errors import IngestionError
from ..models import PlaytestRound
from ..permissions import can_configure
from ..privacy import private
from ..queries import lab_rounds, project_for
from ..rates import consume_rate
from ..receiver import allowed_origin
from ..review import draw
from ..setup_views import denied
from .forms import InvitationForm, SurveyForm
from .models import QUESTIONS, PlaytestInvitation

SURVEYS_PER_MINUTE = 60
MAX_SURVEYS = 10000


def _available(round_):
    try:
        validate_server_url(settings.PUBLIC_BASE_URL)
    except ValueError:
        return False
    return (
        not settings.PLAYTESTS_LOCAL_ONLY
        and not round_.is_test
        and round_.build.adapter == "standard-1"
        and round_.label_status == "final"
        and (not round_.browser_origin or allowed_origin(round_.browser_origin))
        and round_.status == "open"
        and round_.accepts_collection
    )


def _has_cover():
    return Case(When(cover=b"", then=Value(False)), default=Value(True), output_field=BooleanField())


def _manage_body(request, lab, rounds, project_id, round_id, posting):
    round_ = get_object_or_404(rounds.select_for_update(of=("self",)) if posting else rounds, pk=round_id)
    invitation = PlaytestInvitation.objects.filter(round=round_).defer("cover").annotate(has_cover=_has_cover()).first()
    active = bool(invitation and invitation.link_key)
    if posting and request.POST.get("action") == "revoke":
        if active:
            invitation.link_key = None
            invitation.cover = b""
            invitation.save(update_fields=["link_key", "cover"])
        return redirect("invitations:manage", project_id, round_id)

    available = _available(round_)
    hosted = distribution.has_download(round_)
    form = InvitationForm(
        request.POST if posting else None, request.FILES if posting else None, instance=invitation, has_download=hosted
    )
    if posting:
        if request.POST.get("action") != "publish" or active or not available:
            return HttpResponseBadRequest(_("This round cannot publish a new invitation."))
        if form.is_valid():
            invitation = form.save(commit=False)
            invitation.round = round_
            invitation.link_key = uuid.uuid4()
            invitation.cover = form.cleaned_data["artwork"]
            invitation.save()
            return redirect("invitations:manage", project_id, round_id)
    link = ""
    if active and available and (not invitation.hosted or hosted):
        link = settings.PUBLIC_BASE_URL.rstrip("/") + reverse("invitations:play", args=[invitation.token])
    return draw(
        request,
        "playtests/invitations/manage.html",
        {
            "lab": lab,
            "round": round_,
            "form": form,
            "active": active,
            "available": available,
            "hosted": hosted,
            "stored": hosted or distribution.stored_archive(round_),
            "can_host": lab.allow_build_hosting and bool(settings.PLAYTESTS_BUILD_ROOT),
            "invitation": invitation,
            "link": link,
        },
    )


@private
@require_http_methods(["GET", "POST"])
def manage(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    if not can_configure(request.user, lab):
        return denied()
    rounds = (
        lab_rounds(lab)
        .filter(build__adapter="standard-1", is_test=False)
        .defer("label_canonical", "build__telemetry_definition")
    )
    posting = request.method == "POST"
    if posting:
        with transaction.atomic():
            return _manage_body(request, lab, rounds, project_id, round_id, True)
    return _manage_body(request, lab, rounds, project_id, round_id, False)


def _invited(view, *, with_cover=False):
    @wraps(view)
    def wrapped(request, token):
        key = PlaytestInvitation.key_for(token)
        try:
            if not key:
                raise Http404
            invitations = PlaytestInvitation.objects.select_related("round__build__project")
            if with_cover:
                invitations = invitations.defer("round__label_canonical", "round__build__telemetry_definition")
            else:
                invitations = invitations.defer(
                    "cover", "round__label_canonical", "round__build__telemetry_definition"
                ).annotate(has_cover=_has_cover())

            def resolve_and_call():
                invitation = get_object_or_404(invitations, link_key=key)
                if not _available(invitation.round) or (
                    invitation.hosted and not distribution.has_download(invitation.round)
                ):
                    raise Http404
                return view(request, invitation)

            if request.method == "POST":
                # Use the same round lock as publication, revocation, early close and ZIP changes.
                with transaction.atomic():
                    get_object_or_404(
                        PlaytestRound.objects.select_for_update(of=("self",)).only("pk"), invitation__link_key=key
                    )
                    response = resolve_and_call()
            else:
                response = resolve_and_call()
        except Http404:
            response = render(request, "playtests/invitations/unavailable.html", status=404)
        response["Cache-Control"] = "private, no-store"
        response["Referrer-Policy"] = "no-referrer"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response

    return wrapped


@_invited
@require_http_methods(["GET", "HEAD", "POST"])
def play(request, invitation):
    round_ = invitation.round
    submitted = request.COOKIES.get("survey_done") == "1"
    posting = request.method == "POST"
    form = SurveyForm(request.POST if posting else None)
    full = invitation.response_count >= MAX_SURVEYS
    if posting and not submitted and not full:
        try:
            consume_rate(f"survey:{round_.pk}", SURVEYS_PER_MINUTE)
        except IngestionError as exc:
            response = HttpResponse(_("Please try again in a minute."), status=429)
            response["Retry-After"] = str(exc.retry_after)
            return response
        if form.is_valid():
            for name in QUESTIONS:
                counts = invitation.totals.setdefault(name, {})
                value = form.cleaned_data[name]
                counts[value] = counts.get(value, 0) + 1
            invitation.save(update_fields=["totals"])
            response = redirect("invitations:play", invitation.token)
            # The same flag for everyone. It only prevents accidental repeats in this browser.
            response.set_cookie(
                "survey_done",
                "1",
                path=request.path,
                max_age=max(1, int((round_.closes_at - timezone.now()).total_seconds())),
                httponly=True,
                secure=settings.CSRF_COOKIE_SECURE,
                samesite="Lax",
            )
            return response
    return render(
        request,
        "playtests/invitations/play.html",
        {
            "invitation": invitation,
            "game": round_label(round_)["game"],
            "destination": urlsplit(invitation.external_url).hostname,
            "form": form,
            "submitted": submitted,
            "full": full,
        },
        status=429 if full and posting and not submitted else 200,
    )


@require_safe
@partial(_invited, with_cover=True)
def cover(request, invitation):
    if not invitation.cover:
        raise Http404
    response = HttpResponse(bytes(invitation.cover), content_type="image/png")
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_safe
@_invited
def download(request, invitation):
    if not invitation.hosted:
        raise Http404
    return distribution.download(request, invitation.round)
