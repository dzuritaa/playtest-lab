"""Core HTTP security and healthcheck middleware."""

from django.conf import settings
from django.http import JsonResponse

_HEALTHZ_PATHS = frozenset({"/healthz/", "/healthz"})
_HEALTHZ_METHODS = frozenset({"GET", "HEAD"})


class HealthCheckMiddleware:
    """Respond to liveness probes before Host validation or SSL redirects."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info in _HEALTHZ_PATHS and request.method in _HEALTHZ_METHODS:
            response = JsonResponse({"status": "ok"})
            response["Cache-Control"] = "no-store"
            response["X-Content-Type-Options"] = "nosniff"
            response["Referrer-Policy"] = "no-referrer"
            response["X-Frame-Options"] = getattr(settings, "X_FRAME_OPTIONS", "DENY")
            policy = getattr(settings, "CONTENT_SECURITY_POLICY", "")
            if policy:
                response["Content-Security-Policy"] = policy
            return response
        return self.get_response(request)


class ContentSecurityPolicyMiddleware:
    """Attach the configured Content-Security-Policy header to every response."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        policy = getattr(settings, "CONTENT_SECURITY_POLICY", "")
        if policy:
            response.setdefault("Content-Security-Policy", policy)
        return response
