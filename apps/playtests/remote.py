"""Cookie-independent, project-scoped API for the developer CLI."""

from functools import wraps
import hashlib
import json
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Count, Max, Q
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from playtest_lab.manifest import ManifestError

from .collection import collection_error
from .configuration import apply_manifest, client_configuration, set_collection
from .contract import depth, finite_float, reject_constant, unique_keys
from .contract_limits import ROOT, compact
from .errors import ContractViolation, IngestionError
from .ingestion import limits, load_batch, receive_batch
from .models import PlaytestAccessToken, PlaytestRound, PlaytestRun
from .permissions import can_configure
from .receiver import charge_batch
from .review import cached_cohort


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
                        elif token.scope == "editor" and not can_configure(token.issued_to, token.project):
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
        # Human rounds must be opened in the panel, including on self-service instances.
        return failure(
            "operator_required",
            403,
            message="Open or resume a human round from the dashboard with the required permissions.",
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
    stats = runs.aggregate(total=Count("pk"), latest=Max("last_received_at"))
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
            "runs": stats["total"],
            "latest_received_at": stats["latest"],
        }
    )


@endpoint("editor", ("GET",))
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
    summary = cached_cohort(runs_for(round_), round_)
    return JsonResponse({"ok": True, "round_id": str(round_.pk), "is_test": round_.is_test, "summary": summary})


@endpoint("editor", ("GET",))
def rounds(request, project):
    now = timezone.now()
    opened = (
        PlaytestRound.objects.filter(
            build__project=project,
            build__adapter="standard-1",
            opened_at__isnull=False,
            collection_revoked_at__isnull=True,
            closed_at__isnull=True,
            closes_at__gt=now,
        )
        .select_related("build")
        .order_by("-created_at", "-pk")[:100]
    )
    items = [
        {
            "round_id": str(item.pk),
            "name": f"{item.build.label} · {item.label}",
            "is_test": item.is_test,
            "browser_origin": item.browser_origin,
            "accepts_collection": not item.require_browser_origin
            and collection_error(item, project=project) is None
            and (not item.browser_origin or item.browser_origin in settings.PLAYTESTS_ALLOWED_ORIGINS),
        }
        for item in opened
    ]
    payload: dict[str, object] = {"ok": True, "rounds": items}
    if not items:
        paused_count = (
            PlaytestRound.objects.filter(
                build__project=project,
                build__adapter="standard-1",
                opened_at__isnull=True,
                collection_revoked_at__isnull=True,
                closed_at__isnull=True,
            )
            .filter(Q(closes_at__isnull=True) | Q(closes_at__gt=now))
            .count()
        )
        if paused_count:
            payload["paused_rounds"] = paused_count
            payload["hint"] = (
                "No open rounds yet. Open a paused round in Playtest Lab first so the editor can import its FINAL configuration."
            )
    return JsonResponse(payload)


@endpoint("editor", ("POST",))
def probe(request, project, round_id):
    """The server chooses the destination and events. Never trust a client-side synthetic flag."""
    round_ = round_for(project, round_id)
    if round_ is None or round_.build.adapter != "standard-1":
        return failure("round_unavailable", 404)
    if not round_.is_test:
        return failure("synthetic_only", 403)
    if round_.status != "open" or round_.collection_paused or round_.collection_revoked_at:
        return failure("round_not_open", 409)
    if round_.browser_origin and round_.browser_origin not in settings.PLAYTESTS_ALLOWED_ORIGINS:
        return failure("origin_not_allowlisted", 403)
    if round_.require_browser_origin:
        return failure("browser_required", 403, message="Test this round from its configured Web build.")
    sample = json.loads((ROOT / "standard-1/batch.json").read_text())
    sample.update(collection_id=str(round_.collection_id), build_id=str(round_.build_id), round_id=str(round_.pk))
    # The round's random UUID reserves one synthetic identity, regardless of editor retries.
    sample["tester_id"] = str(round_.pk)
    for key in ("session_id", "run_id", "batch_id"):
        sample[key] = str(uuid.uuid4())
    points = round_.build.telemetry_definition["checkpoints"][:3]
    events = sample["events"]
    sample["events"] = [events[0], *events[1 : 1 + len(points)], events[-1]]
    for event, name in zip(sample["events"][1:], points):
        event["data"]["name"] = name
    for sequence, event in enumerate(sample["events"], 1):
        event.update(event_id=str(uuid.uuid4()), sequence=sequence)
    try:
        batch = load_batch(compact(sample))
        charge_batch(project.pk, batch, limits(project))
        result = receive_batch(batch)
    except IngestionError as exc:
        response = failure(exc.code, exc.status)
        if exc.retry_after:
            response["Retry-After"] = str(exc.retry_after)
        return response
    except ContractViolation as exc:
        return failure(exc.code, 422)
    return JsonResponse({"ok": True, "round_id": str(round_.pk), "accepted_events": result.receipt.accepted_events})
