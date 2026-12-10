"""Core HTTP security middleware."""

from django.conf import settings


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
