"""Read-only demo UI; HTTP ingestion remains restricted to seeded test rounds."""

import io
import json
from pathlib import Path
import re

from django.http import HttpResponse, JsonResponse

BANNER = (
    '<aside class="lab-callout" role="note">'
    "<p><strong>DEMO — synthetic data</strong> · "
    "Fabricated Signal Garden observations. No human playtests. Read-only local evaluation.</p>"
    "</aside>"
)

READ_ONLY_HTML = (
    "<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Read-only demo</title></head>"
    "<body><main><aside class='lab-callout' role='note'>"
    "<p><strong>Read-only demo.</strong> Changes cannot be saved in this evaluation instance. "
    "<a href='/playtests/'>Return to Playtest Lab</a>.</p>"
    "</aside></main></body></html>"
)

ALLOWED_POST_PATHS = {
    "/accounts/login/",
    "/accounts/logout/",
    "/admin/login/",
    "/admin/logout/",
    "/i18n/setlang/",
}


class DemoGuard:
    def __init__(self, get_response):
        self.get_response = get_response
        self.metadata = json.loads(Path("/demo-state/paths.json").read_text())

    def __call__(self, request):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if request.path == "/api/playtests/v1/batches/" and request.method == "POST":
                # Inspect a bounded copy; the real receiver still enforces its full contract.
                raw = request.read(65_537)
                request._stream = io.BytesIO(raw)
                try:
                    batch = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    batch = None
                from apps.playtests.models import PlaytestRound

                if not (
                    isinstance(batch, dict)
                    and batch.get("round_id") in (self.metadata["active"], self.metadata["paused"])
                    and PlaytestRound.objects.filter(pk=batch["round_id"], is_test=True).exists()
                ):
                    return JsonResponse({"error": "demo_synthetic_only"}, status=403)
            elif request.path not in ALLOWED_POST_PATHS:
                wants_json = (
                    request.path.startswith("/api/")
                    or request.content_type == "application/json"
                    or "application/json" in request.headers.get("Accept", "")
                )
                if wants_json:
                    return JsonResponse({"error": "demo_read_only"}, status=403)
                return HttpResponse(READ_ONLY_HTML, status=403, content_type="text/html; charset=utf-8")
        response = self.get_response(request)
        response["X-Playtest-Lab-Demo"] = "synthetic-data-only"
        if not response.streaming and response.get("Content-Type", "").startswith("text/html"):
            response.content = re.sub(
                rb"(<body\b[^>]*>)", lambda match: match[0] + BANNER.encode(), response.content, count=1
            )
            response["Content-Length"] = len(response.content)
        return response
