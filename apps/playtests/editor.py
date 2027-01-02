"""Temporary game editor pairing. No project secrets appear in build settings."""

from datetime import timedelta
import hashlib
import secrets
import uuid

from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .models import PlaytestAccessToken
from .permissions import can_configure
from .privacy import private
from .queries import lab_rounds, project_for
from .review import draw


def _round_back_url(request, lab):
    raw = (request.GET.get("round") or "").strip()
    if not raw:
        return ""
    try:
        round_uuid = uuid.UUID(raw)
    except ValueError:
        return ""
    round_id = lab_rounds(lab).filter(pk=round_uuid).values_list("pk", flat=True).first()
    return reverse("playtests:connect", args=[lab.pk, round_id]) if round_id else ""


@private
@require_http_methods(["GET", "POST"])
def pair(request, project_id):
    lab = project_for(request.user, project_id)
    if not can_configure(request.user, lab):
        return HttpResponseForbidden()
    tokens = PlaytestAccessToken.objects.filter(project=lab, scope="editor", issued_to=request.user)
    secret = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action not in ("pair", "disconnect"):
            return HttpResponseBadRequest()
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=request.user.pk)
            tokens.delete()
            if action == "disconnect":
                return redirect("playtests:pair", project_id=lab.pk)
            secret = "ptl_" + secrets.token_urlsafe(32)
            tokens.create(
                project=lab,
                scope="editor",
                issued_to=request.user,
                label="Game editor",
                digest=hashlib.sha256(secret.encode()).hexdigest(),
                expires_at=timezone.now() + timedelta(minutes=15),
            )
    return draw(
        request,
        "playtests/setup/pair.html",
        {
            "lab": lab,
            "secret": secret,
            "active": tokens.filter(expires_at__gt=timezone.now()).first(),
            "round_back_url": _round_back_url(request, lab),
        },
    )
