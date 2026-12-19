"""Cookie-independent, project-scoped API for the developer CLI."""

from functools import wraps
import hashlib
import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Max
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from playtest_lab.manifest import ManifestError

from .cohorts import cohort
from .collection import collection_error
from .configuration import apply_manifest, client_configuration, set_collection
from .contract import depth, finite_float, reject_constant, unique_keys
from .models import PlaytestAccessToken, PlaytestRound, PlaytestRun


def failure(code, status, *, path="/", message="Check credentials, scope and configuration."):
    return JsonResponse(
        {"ok": False, "error": {"code": code, "path": path, "message": message, "retryable": status in (429, 503)}},
        status=status,
    )


def endpoint(scope, methods):
    def decorate(view):
        @csrf_exempt  # Only Authorization bearer tokens authenticate this API; cookies are ignored.
        @wraps(view)
        def wrapped(request, project_id, **kwargs):
            try:
                header = request.headers.get("Authorization", "")
                if not header.startswith("Bearer ptl_") or len(header) > 128:
                    response = failure("authentication_required", 401)
                else:
                    digest = hashlib.sha256(header[7:].encode()).hexdigest()
                    with transaction.atomic():
                        # Lock the token row on writes so revocation and a write cannot pass each other mid-operation.
                        # Read-only endpoints avoid row locks so concurrent status/report calls do not serialize.
                        read_only = set(methods) <= {"GET", "HEAD"}
                        tokens = (
                            PlaytestAccessToken.objects
                            if read_only
                            else PlaytestAccessToken.objects.select_for_update()
                        )
                        token = (
                            tokens.select_related("project")
                            .filter(digest=digest, revoked_at__isnull=True, expires_at__gt=timezone.now())
                            .first()
                        )
                        if token is None:
                            response = failure("authentication_required", 401)
                        elif str(token.project_id) != str(project_id) or not token.permits(scope):
                            response = failure("scope_denied", 403)
                        elif request.method not in methods:
                            response = failure("method_not_allowed", 405)
                            response["Allow"] = ", ".join(methods)
                        else:
                            response = view(request, token.project, **kwargs)
            except ManifestError as exc:
                response = failure(
                    exc.code, 409 if exc.code.endswith("conflict") else 422, path=exc.path, message=exc.message
                )
            except ValidationError as exc:
                fields = getattr(exc, "message_dict", {})
                response = failure(
                    "configuration_invalid",
                    422,
                    path="/" + next(iter(fields), ""),
                    message="Check field bounds, round dates and immutable configuration.",
                )
            except DatabaseError:
                response = failure("storage_unavailable", 503)
                response["Retry-After"] = "1"
            response["Cache-Control"] = "private, no-store"
            response["Referrer-Policy"] = "no-referrer"
            response["X-Robots-Tag"] = "noindex, nofollow"
            response["Vary"] = "Authorization"
            if response.status_code == 401:
                response["WWW-Authenticate"] = "Bearer"
            return response

        return wrapped

    return decorate


def body(request):
    if request.content_type != "application/json" or request.headers.get("Content-Encoding", "identity") != "identity":
        raise ManifestError("json_required")
    raw = request.read(65537)
    if len(raw) > 65536:
        raise ManifestError("body_too_large")
    try:
        value = json.loads(raw, object_pairs_hook=unique_keys, parse_constant=reject_constant, parse_float=finite_float)
        if depth(value) > 32:
            raise ValueError("json_too_deep")
        return value
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ManifestError("invalid_json") from exc


@endpoint("configure", ("POST",))
def apply(request, project):
    if set(request.GET) - {"dry_run"} or request.GET.get("dry_run", "false") not in ("true", "false"):
        return failure("invalid_query", 422)
    manifest = body(request)
    result = apply_manifest(project, manifest, dry_run=request.GET.get("dry_run") == "true")
    return JsonResponse({"ok": True, **result})


def round_for(project, round_id):
    return PlaytestRound.objects.select_related("build__project").filter(build__project=project, pk=round_id).first()


@endpoint("configure", ("POST",))
def collection(request, project, round_id, action):
    round_ = round_for(project, round_id)
    if round_ is None or round_.build.adapter != "standard-1":
        return failure("round_unavailable", 404)
    if action == "open" and not round_.is_test:
        # Real players see the operator on the frozen label: only an operator opens or resumes human rounds.
        return failure(
            "operator_required",
            403,
            message="An operator opens or resumes rounds for human playtesters.",
        )
    round_ = set_collection(round_, action)
    return JsonResponse(
        {"ok": True, "round_id": str(round_.pk), "status": round_.status, "paused": round_.collection_paused}
    )


def runs_for(round_):
    return (
        PlaytestRun.objects.filter(project_id=round_.build.project_id, round=round_, expires_at__gt=timezone.now())
        .select_related("tester", "round__build")
        .order_by("-first_received_at", "-pk")
    )


@endpoint("read", ("GET",))
def status(request, project, round_id):
    round_ = round_for(project, round_id)
    if round_ is None:
        return failure("round_unavailable", 404)
    runs = runs_for(round_)
    error = collection_error(round_, detail=True)
    origin_allowed = not round_.browser_origin or round_.browser_origin in settings.PLAYTESTS_ALLOWED_ORIGINS
    return JsonResponse(
        {
            "ok": True,
            "round_id": str(round_.pk),
            "status": round_.status,
            "paused": round_.collection_paused,
            "is_test": round_.is_test,
            "accepts_collection": error is None and origin_allowed,
            "collection_error": error.code if error else (None if origin_allowed else "origin_not_allowlisted"),
            "runs": runs.count(),
            "latest_received_at": runs.aggregate(value=Max("last_received_at"))["value"],
        }
    )


@endpoint("configure", ("GET",))
def config(request, project, round_id):
    round_ = round_for(project, round_id)
    if round_ is None or round_.build.adapter != "standard-1":
        return failure("round_unavailable", 404)
    return JsonResponse({"ok": True, "configuration": client_configuration(round_)})


@endpoint("read", ("GET",))
def report(request, project, round_id):
    round_ = round_for(project, round_id)
    if round_ is None:
        return failure("round_unavailable", 404)
    summary = cohort(
        runs_for(round_), round_.build.adapter, checkpoints=round_.build.telemetry_definition.get("checkpoints")
    )
    return JsonResponse({"ok": True, "round_id": str(round_.pk), "is_test": round_.is_test, "summary": summary})
