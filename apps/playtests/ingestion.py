"""Transactional receipt of immutable, bounded event batches."""

import calendar
from datetime import timezone as datetime_timezone
import hashlib
import json

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .collection import collection_error
from .comments import redact
from .contract import LIMITS, InvalidJSON, compact, validate_bytes
from .errors import ContractViolation, IngestionError
from .models import (
    PlaytestBudget,
    PlaytestComment,
    PlaytestEvent,
    PlaytestProject,
    PlaytestReceipt,
    PlaytestRound,
    PlaytestRun,
    PlaytestSession,
    PlaytestTester,
)


def limits():
    return {**LIMITS, **getattr(settings, "PLAYTESTS_INGESTION_LIMITS", {})}


def normalized(value):
    if isinstance(value, dict):
        return {key: normalized(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [normalized(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def canonical(value):
    return compact(normalized(value))


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def load_batch(raw):
    try:
        return validate_bytes(raw)
    except (InvalidJSON, UnicodeError, json.JSONDecodeError, RecursionError):
        raise IngestionError("invalid_json", 400) from None
    except ContractViolation:
        raise
    except ValueError as exc:
        code = str(exc).split(" ", 1)[0]
        if code in ("body_too_large", "event_too_large"):
            raise IngestionError("payload_too_large", 413) from None
        if code in ("Duplicate", "Non-finite", "json_too_deep"):
            raise IngestionError("invalid_json", 400) from None
        raise IngestionError("unsupported_version" if code == "unsupported_version" else "schema_invalid") from None


def six_months_after(value):
    value = value.astimezone(datetime_timezone.utc)
    month_index = value.year * 12 + value.month - 1 + LIMITS["retention_calendar_months"]
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    return value.replace(year=year, month=month, day=min(value.day, calendar.monthrange(year, month)[1]))


def check_collection(round_, project, now, origin):
    if origin and origin != round_.browser_origin:
        raise IngestionError("origin_denied", 403)
    error = collection_error(round_, project=project, now=now)
    if error:
        raise error


def validate_stream(items, coverage, adapter="awakening-1"):
    from .adapters import get_adapter

    return get_adapter(adapter).validate_stream(items, coverage)


def receive_batch(batch, *, origin=None):
    """Lock project, then round; commit events/comments/receipt as one unit."""
    configured = limits()
    initial = PlaytestRound.objects.filter(collection_id=batch["collection_id"]).values("build__project_id").first()
    if initial is None:
        raise IngestionError("collection_unavailable", 404)
    with transaction.atomic():
        project = PlaytestProject.objects.select_for_update().get(pk=initial["build__project_id"])
        round_ = (
            PlaytestRound.objects.select_for_update(of=("self",))
            .select_related("build")
            .get(collection_id=batch["collection_id"])
        )
        now = timezone.now()
        check_collection(round_, project, now, origin)
        if (
            str(round_.pk) != batch["round_id"]
            or str(round_.build_id) != batch["build_id"]
            or round_.build.adapter != batch["adapter"]
        ):
            raise IngestionError("collection_unavailable", 404)
        # A build plays one ruleset; a run started under another rules version is incompatible.
        if any(
            event["type"] in ("run_started", "capture_started") and event["data"]["ruleset"] != round_.build.ruleset
            for event in batch["events"]
        ):
            raise IngestionError("unsupported_version", 422)
        batch_hash = digest(batch)
        prior = (
            PlaytestReceipt.objects.select_related("run").filter(project=project, batch_id=batch["batch_id"]).first()
        )
        if prior:
            if prior.run.expires_at <= now:
                raise IngestionError("run_expired", 410)
            if prior.content_hash != batch_hash:
                raise IngestionError("content_conflict", 409)
            return prior, False
        run = PlaytestRun.objects.filter(project=project, client_id=batch["run_id"]).select_related("tester").first()
        if run:
            if run.expires_at <= now:
                raise IngestionError("run_expired", 410)
            if (
                run.round_id != round_.pk
                or str(run.tester.client_id) != batch["tester_id"]
                or run.coverage != batch["coverage"]
            ):
                raise IngestionError("content_conflict", 409)
        else:
            tester, _ = PlaytestTester.objects.get_or_create(round=round_, client_id=batch["tester_id"])
            run = PlaytestRun.objects.create(
                project=project,
                round=round_,
                tester=tester,
                client_id=batch["run_id"],
                coverage=batch["coverage"],
                first_received_at=now,
                expires_at=six_months_after(now),
            )
        if run.receipts.count() >= configured["max_receipts_per_run"]:
            raise IngestionError("quota_exceeded", 429, 86400)
        session, new_session = PlaytestSession.objects.get_or_create(run=run, client_id=batch["session_id"])
        if new_session and run.sessions.count() > configured["max_session_count"]:
            raise IngestionError("quota_exceeded", 429, 86400)
        existing = list(run.events.select_related("session").all()[: configured["max_sequence"] + 1])
        by_id = {str(item.client_id): item for item in existing}
        by_sequence = {item.sequence: item for item in existing}
        fresh = []
        for event in batch["events"]:
            event_hash = digest({"session_id": batch["session_id"], "event": event})
            old = by_id.get(event["event_id"]) or by_sequence.get(event["sequence"])
            if old:
                if old.content_hash != event_hash:
                    raise IngestionError("content_conflict", 409)
            else:
                fresh.append(
                    PlaytestEvent(
                        run=run,
                        session=session,
                        client_id=event["event_id"],
                        sequence=event["sequence"],
                        content_hash=event_hash,
                        payload=normalized(event),
                        size_bytes=len(canonical(event)),
                    )
                )
        if len(existing) + len(fresh) > configured["max_sequence"]:
            raise IngestionError("quota_exceeded", 429, 86400)
        items = [(str(item.session.client_id), item.payload) for item in existing]
        items += [(batch["session_id"], item.payload) for item in fresh]
        run.has_gaps = validate_stream(items, run.coverage, round_.build.adapter)
        # Acknowledge disabled comments by dropping them, so legacy clients do not retry.
        comment = batch.get("comment") if round_.comments_enabled else None
        redacted = False
        comment_hash = digest(comment) if comment else ""
        if comment:
            text, redacted = redact(comment["text"])
            comment = {**comment, "text": text}
        new_comment = False
        if comment:
            old = run.comments.filter(client_id=comment["comment_id"]).first()
            if old and ((old.content_hash and old.content_hash != comment_hash) or old.text != comment["text"]):
                raise IngestionError("content_conflict", 409)
            if not old:
                if run.comments.count() >= configured["max_comments_per_run"]:
                    raise IngestionError("quota_exceeded", 429, 86400)
                new_comment = True
        byte_count = sum(item.size_bytes for item in fresh) + configured["receipt_metadata_bytes"]
        if new_comment:
            byte_count += len(canonical(comment))
        budget, _ = PlaytestBudget.objects.get_or_create(project=project)
        if budget.quota_day != now.date():
            budget.quota_day, budget.daily_events, budget.daily_bytes = now.date(), 0, 0
        checks = (
            (budget.daily_events + len(fresh), configured["max_project_events_per_day"]),
            (budget.daily_bytes + byte_count, configured["max_project_payload_bytes_per_day"]),
            (budget.retained_events + len(fresh), configured["max_project_retained_events"]),
            (budget.retained_bytes + byte_count, configured["max_project_retained_payload_bytes"]),
        )
        if any(amount > maximum for amount, maximum in checks):
            raise IngestionError("quota_exceeded", 429, 86400)
        budget.daily_events += len(fresh)
        budget.retained_events += len(fresh)
        budget.daily_bytes += byte_count
        budget.retained_bytes += byte_count
        budget.save()
        PlaytestEvent.objects.bulk_create(fresh)
        if new_comment:
            PlaytestComment.objects.create(
                run=run,
                client_id=comment["comment_id"],
                text=comment["text"],
                redacted=redacted,
                content_hash=comment_hash,
            )
        from .adapters import get_adapter
        from .reporting import summarize_for

        run.summary = summarize_for(
            round_.build.adapter, sorted(items, key=lambda item: item[1]["sequence"]), run.coverage
        )
        run.summary_version = get_adapter(round_.build.adapter).SUMMARY_VERSION
        run.save(update_fields=["has_gaps", "summary", "summary_version"])
        receipt = PlaytestReceipt.objects.create(
            project=project,
            run=run,
            batch_id=batch["batch_id"],
            content_hash=batch_hash,
            accepted_events=len(fresh),
            accepted_comment=new_comment,
            received_at=now,
            metadata_bytes=configured["receipt_metadata_bytes"],
        )
        receipt.new_payload_bytes = byte_count - configured["receipt_metadata_bytes"]
    return receipt, True
