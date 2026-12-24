"""Verify control of the mailbox before storing any account or project."""

import secrets

from django.contrib.auth import get_user_model, login
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from ..errors import IngestionError
from ..rates import cleanup_rate_windows, consume_rate
from .forms import SignupForm, StudioForm
from .policy import available, create_owned_game

User = get_user_model()
PENDING = "playtests_signup"


def throttled(request, error):
    response = render(request, "playtests/cloud/signup.html", {"throttled": True}, status=429)
    response["Retry-After"] = str(error.retry_after)
    return response


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def signup(request):
    if not available(request):
        raise Http404
    if request.user.is_authenticated:
        return redirect("playtests:index")
    form = SignupForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"].lower()
        try:
            cleanup_rate_windows()
            consume_rate("signup:global", 20)
            consume_rate("signup:" + salted_hmac("signup-email", email).hexdigest(), 1)
        except IngestionError as exc:
            return throttled(request, exc)
        code = secrets.token_hex(8)
        try:
            sent = send_mail(
                _("Confirm your Playtest Lab email"),
                _(
                    "Your verification code is %(code)s. It expires in 10 minutes. If you did not request it, ignore this message."
                )
                % {"code": code},
                None,
                [email],
            )
        except OSError:
            sent = False
        if not sent:
            form.add_error(None, _("We could not send the verification email. Please try again later."))
            return render(request, "playtests/cloud/signup.html", {"form": form}, status=503)
        request.session.set_expiry(600)
        request.session[PENDING] = {
            "email": email,
            "digest": salted_hmac("signup-code", code).hexdigest(),
            "expires": timezone.now().timestamp() + 600,
        }
        return redirect("cloud:verify")
    return render(request, "playtests/cloud/signup.html", {"form": form})


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def verify(request):
    if not available(request):
        raise Http404
    if request.user.is_authenticated:
        return redirect("playtests:index")
    pending = request.session.get(PENDING)
    if not pending or pending["expires"] <= timezone.now().timestamp():
        request.session.pop(PENDING, None)
        return redirect("cloud:signup")
    email = pending["email"]
    form = StudioForm(request.POST if request.method == "POST" else None, instance=User(username=email, email=email))
    if request.method == "POST":
        try:
            consume_rate("verify:" + pending["digest"], 5)
        except IngestionError as exc:
            return throttled(request, exc)
        if form.is_valid():
            digest = salted_hmac("signup-code", form.cleaned_data["code"]).hexdigest()
            if not constant_time_compare(pending["digest"], digest):
                form.add_error("code", _("Invalid verification code."))
            else:
                matches = User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email))
                if not matches.exists():
                    try:
                        with transaction.atomic():
                            user = form.save()
                            lab = create_owned_game(
                                user, form.cleaned_data["title"], studio_name=form.cleaned_data["studio_name"]
                            )
                    except IntegrityError:
                        if not matches.exists():
                            raise
                    else:
                        del request.session[PENDING]
                        request.session.set_expiry(None)
                        login(request, user)
                        return redirect("playtests:new_build", project_id=lab.pk)
                form.add_error(None, _("This address already has an account. Sign in or contact the operator."))
    return render(request, "playtests/cloud/signup.html", {"form": form, "email": email})
