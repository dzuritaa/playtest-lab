"""Uniform privacy policy for private metadata and review responses."""

from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.utils.translation import gettext as _

from .permissions import is_active_user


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
                response = HttpResponse(_("This resource is not available."), status=404)
        response["Cache-Control"] = "private, no-store"
        response["X-Robots-Tag"] = "noindex, nofollow"
        response["Referrer-Policy"] = "no-referrer"
        patch_vary_headers(response, ("HX-Request", "HX-Target", "Cookie"))
        return response

    return wrapped
