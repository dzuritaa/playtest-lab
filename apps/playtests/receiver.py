"""Upload-only, cookie-independent endpoint with exact-origin CORS."""

import logging
from time import perf_counter
from urllib.parse import urlsplit

from django.conf import settings
from django.db import DatabaseError
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.views.decorators.csrf import csrf_exempt

from .errors import ContractViolation, IngestionError
from .ingestion import check_collection, check_identity, limits, load_batch, receive_batch
from .models import PlaytestRound
from .operations import observe
from .rates import cleanup_rate_windows, consume_rate

logger = logging.getLogger(__name__)


def valid_origin(origin):
    try:
        parsed = urlsplit(origin)
        parsed.port  # Reject invalid/out-of-range ports without reflecting them.
        return bool(
            len(origin) <= 200
            and parsed.scheme == "https"
            and parsed.hostname
            and origin == f"{parsed.scheme}://{parsed.netloc}"
            and not parsed.username
            and not parsed.password
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
        )
    except (TypeError, ValueError):
        return False


def allowed_origin(origin):
    return bool(origin and valid_origin(origin) and origin in settings.PLAYTESTS_ALLOWED_ORIGINS)


def finish(response, origin):
    response["Cache-Control"] = "private, no-store"
    response["X-Robots-Tag"] = "noindex, nofollow"
    patch_vary_headers(response, ["Origin"])
    if allowed_origin(origin):
        response["Access-Control-Allow-Origin"] = origin
        response["Access-Control-Expose-Headers"] = "Retry-After"
    return response


@csrf_exempt
def batches(request):
    started = perf_counter()
    received_bytes = accepted_events = accepted_bytes = 0
    admitted = False
    origin = request.headers.get("Origin")

    def measured(response):
        if admitted:
            observe(
                method=request.method,
                status=response.status_code,
                received_bytes=received_bytes,
                accepted_events=accepted_events,
                accepted_payload_bytes=accepted_bytes,
                duration_ms=(perf_counter() - started) * 1000,
            )
        elif settings.PLAYTESTS_COLLECTION_ENABLED and response.status_code >= 400:
            logger.info("playtest_admission_rejected status=%d", response.status_code)
        return finish(response, origin)

    try:
        if request.method not in ("POST", "OPTIONS"):
            response = JsonResponse({"error": "method_not_allowed"}, status=405)
            response["Allow"] = "POST, OPTIONS"
            return measured(response)
        if not settings.PLAYTESTS_COLLECTION_ENABLED:
            raise IngestionError("collection_paused", 503, 120)
        if origin and not allowed_origin(origin):
            raise IngestionError("origin_denied", 403)
        if request.method == "OPTIONS":
            headers = {
                item.strip().lower()
                for item in request.headers.get("Access-Control-Request-Headers", "").split(",")
                if item.strip()
            }
            if (
                not origin
                or request.headers.get("Access-Control-Request-Method") != "POST"
                or headers - {"content-type"}
            ):
                raise IngestionError("origin_denied", 403)
            response = HttpResponse(status=204)
            response["Access-Control-Allow-Methods"] = "POST, OPTIONS"
            response["Access-Control-Allow-Headers"] = "Content-Type"
            response["Access-Control-Max-Age"] = "300"
            return measured(response)
        configured = limits()
        if (
            request.content_type != "application/json"
            or request.headers.get("Content-Encoding", "identity").lower() != "identity"
        ):
            raise IngestionError("unsupported_media_type", 415)
        raw = request.read(configured["max_body_bytes"] + 1)
        received_bytes = len(raw)
        batch = load_batch(raw)
        round_ = (
            PlaytestRound.objects.select_related("build__project").filter(collection_id=batch["collection_id"]).first()
        )
        if round_ is None:
            raise IngestionError("collection_unavailable", 404)
        # Reject unavailable collections and mismatched build identities before
        # charging any tenant or shared window. receive_batch rechecks under lock.
        check_collection(round_, round_.build.project, timezone.now(), origin)
        check_identity(round_, batch)
        project_id = round_.build.project_id
        admitted = True
        consume_rate(f"project:{project_id}", configured["requests_per_project_per_minute"])
        # Last-resort circuit breaker: a project cannot spend another tenant's share
        # once its own window is exhausted. Edge limits still handle per-IP abuse.
        consume_rate("global", configured["requests_global_per_minute"])
        cleanup_rate_windows()
        consume_rate(f"run:{project_id}:{batch['run_id']}", configured["requests_per_run_per_minute"], burst=True)
        receipt, created = receive_batch(batch, origin=origin)
        accepted_events = receipt.accepted_events if created else 0
        accepted_bytes = getattr(receipt, "new_payload_bytes", 0) if created else 0
        response = JsonResponse(
            {
                "receipt_id": str(receipt.pk),
                "batch_id": str(receipt.batch_id),
                "accepted_events": receipt.accepted_events,
                "accepted_comment": receipt.accepted_comment,
                "run_expires_at": receipt.run.expires_at,
            },
            status=201 if created else 200,
        )
    except ContractViolation as exc:
        code = {"invalid": "schema_invalid", "too_large": "payload_too_large"}.get(exc.kind, exc.code)
        response = JsonResponse({"error": code}, status={"invalid": 422, "conflict": 409, "too_large": 413}[exc.kind])
    except IngestionError as exc:
        response = JsonResponse({"error": exc.code}, status=exc.status)
        if exc.retry_after:
            response["Retry-After"] = str(exc.retry_after)
    except DatabaseError:
        # SQL error text may contain input. Log only a stable diagnostic code.
        logger.error("playtest_storage_unavailable")
        response = JsonResponse({"error": "storage_unavailable"}, status=503)
        response["Retry-After"] = "30"
    return measured(response)
