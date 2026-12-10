"""Transactional receipt of immutable, bounded event batches.

Lock order (see docs/ingestion.md): project row FOR SHARE, round row FOR SHARE,
run row FOR UPDATE, then the project budget row by one conditional UPDATE as the
last statement. Maintenance (purge, rebuild, reconcile, import) takes the project
row FOR UPDATE first, so it never overlaps a batch of the same project.
"""

import calendar
from datetime import timezone as datetime_timezone
import hashlib
import json

from django.db import IntegrityError, connection, transaction
from django.db.models import Case, F, Q, Value, When
from django.utils import timezone

from .adapters import descriptor
from .adapters.state import StateMismatch
from .collection import collection_error
from .comments import redact
from .contract import LIMITS, InvalidJSON, compact, depth, validate_bytes
from .errors import ContractViolation, IngestionError
from .models import (
    PlaytestBudget,
    PlaytestComment,
    PlaytestEvent,
    PlaytestProject,
    PlaytestReceipt,
    PlaytestRound,
    PlaytestRun,
    PlaytestRunState,
    PlaytestSession,
    PlaytestTester,
)
from .policy import limits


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
        configured = limits()
        if len(raw) > configured["max_body_bytes"]:
            raise IngestionError("payload_too_large", 413)
        batch = validate_bytes(raw)
        if len(raw) > configured["max_body_bytes"] or any(
            len(compact(event)) > configured["max_event_bytes"] for event in batch["events"]
        ):
            raise IngestionError("payload_too_large", 413)
        if depth(batch) > configured["max_json_depth"]:
            raise IngestionError("invalid_json", 400)
        if any(value > configured["max_clock_ms"] for event in batch["events"] for value in event["clock"].values()):
            raise IngestionError("schema_invalid", 422)
        if len(batch["events"]) > configured["max_events_per_batch"] or (
            batch.get("comment") and len(batch["comment"]["text"]) > configured["max_comment_characters"]
        ):
            raise IngestionError("schema_invalid", 422)
        return batch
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
    if (round_.require_browser_origin and not origin) or (origin and origin != round_.browser_origin):
        raise IngestionError("origin_denied", 403)
    error = collection_error(round_, project=project, now=now)
    if error:
        raise error


def by_sequence(items):
    return sorted(items, key=lambda item: item[1]["sequence"])


def share_lock(model, pk):
    """PostgreSQL FOR SHARE: batches of one project run in parallel, while any
    FOR UPDATE holder of the same row (maintenance, round close/revoke, project
    edits) waits for them and blocks new ones. SQLite serializes writers anyway."""
    if connection.vendor != "postgresql":
        return
    quote = connection.ops.quote_name
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT 1 FROM {quote(model._meta.db_table)} WHERE {quote(model._meta.pk.column)} = %s FOR SHARE",
            [pk],
        )


def stored_items(run, maximum):
    """Every stored event of a run as (session client id, payload): the full-replay input."""
    rows = run.events.order_by("sequence").values_list("session__client_id", "payload")[: maximum + 1]
    return [(str(session_id), payload) for session_id, payload in rows]


def replay(adapter, items, coverage):
    """Validate and summarize a whole run. Returns (has_gaps, summary, state or None)."""
    adapter = descriptor(adapter)
    items = by_sequence([(str(session_id), event) for session_id, event in items])
    if adapter.state_version is None:
        has_gaps = adapter.implementation.validate_stream(items, coverage)
        return has_gaps, summarize(adapter, items, coverage), None
    state = adapter.start_state(coverage)
    state.validate(items)
    state.summarize(items)
    return state.has_gaps, state.result(), state


def summarize(adapter, items, coverage):
    from .reporting import summarize_for

    return summarize_for(adapter.name, items, coverage)


def save_state(run, adapter, state, last_sequence, event_count, *, exists):
    stream, summary = state.dump()
    values = {
        "version": adapter.state_version,
        "last_sequence": last_sequence,
        "event_count": event_count,
        "stream": stream,
        "summary": summary,
    }
    if exists:
        PlaytestRunState.objects.filter(run=run).update(**values)
    else:
        PlaytestRunState.objects.create(run=run, **values)


def resumable(adapter, run, row, fresh_items):
    """Stored state that can absorb these events in sequence order, or None (full replay)."""
    if row is None or row.version != adapter.state_version:
        return None
    if fresh_items and fresh_items[0][1]["sequence"] <= row.last_sequence:
        return None
    try:
        return adapter.resume_state(run.coverage, row.stream, row.summary)
    except StateMismatch:
        return None


def locked_run(project, client_id):
    query = PlaytestRun.objects.filter(project=project, client_id=client_id).select_related("tester")
    return query.select_for_update(of=("self",)).first()


def prior_receipt(project, batch_id):
    return PlaytestReceipt.objects.select_related("run").filter(project=project, batch_id=batch_id).first()


def replayed(prior, now, batch_hash):
    if prior.run.expires_at <= now:
        raise IngestionError("run_expired", 410)
    if prior.content_hash != batch_hash:
        raise IngestionError("content_conflict", 409)
    return prior, False


def create_run(project, round_, batch, now):
    """Insert the run, or return None when a concurrent batch committed it first."""
    tester, _ = PlaytestTester.objects.get_or_create(round=round_, client_id=batch["tester_id"])
    try:
        with transaction.atomic():
            return PlaytestRun.objects.create(
                project=project,
                round=round_,
                tester=tester,
                client_id=batch["run_id"],
                coverage=batch["coverage"],
                first_received_at=now,
                expires_at=six_months_after(now),
            )
    except IntegrityError:
        return None


def stored_matches(run, events):
    """Only the stored events a batch could repeat or collide with: bounded by batch size."""
    ids = [event["event_id"] for event in events]
    sequences = [event["sequence"] for event in events]
    rows = run.events.filter(Q(client_id__in=ids) | Q(sequence__in=sequences)).values_list(
        "client_id", "sequence", "content_hash"
    )
    by_id, by_sequence = {}, {}
    for client_id, sequence, content_hash in rows:
        by_id[str(client_id)] = by_sequence[sequence] = content_hash
    return by_id, by_sequence


def over_budget(budget, events, byte_count, today, configured):
    daily_events, daily_bytes = (budget.daily_events, budget.daily_bytes) if budget.quota_day == today else (0, 0)
    return (
        daily_events + events > configured["max_project_events_per_day"]
        or daily_bytes + byte_count > configured["max_project_payload_bytes_per_day"]
        or budget.retained_events + events > configured["max_project_retained_events"]
        or budget.retained_bytes + byte_count > configured["max_project_retained_payload_bytes"]
    )


def charge_budget(project, events, byte_count, today, configured):
    """One conditional UPDATE: concurrent batches can never overshoot a quota.

    PostgreSQL re-evaluates the WHERE clause on the latest row version after waiting
    for a concurrent writer, so the check and the increment are atomic. The row lock
    is held only from this statement to commit, which follows immediately.
    """
    if (
        events > configured["max_project_events_per_day"]
        or byte_count > configured["max_project_payload_bytes_per_day"]
    ):
        return False
    same_day = Q(quota_day=today)
    fits_today = same_day & Q(
        daily_events__lte=configured["max_project_events_per_day"] - events,
        daily_bytes__lte=configured["max_project_payload_bytes_per_day"] - byte_count,
    )
    return bool(
        PlaytestBudget.objects.filter(
            Q(project=project),
            fits_today | ~same_day,
            retained_events__lte=configured["max_project_retained_events"] - events,
            retained_bytes__lte=configured["max_project_retained_payload_bytes"] - byte_count,
        ).update(
            daily_events=Case(When(same_day, then=F("daily_events") + events), default=Value(events)),
            daily_bytes=Case(When(same_day, then=F("daily_bytes") + byte_count), default=Value(byte_count)),
            quota_day=today,
            retained_events=F("retained_events") + events,
            retained_bytes=F("retained_bytes") + byte_count,
        )
    )


def fresh_events(run, session, batch):
    """Deduplicate only IDs/sequences mentioned in this batch, rejecting changed content."""
    hash_by_id, hash_by_sequence = stored_matches(run, batch["events"])
    fresh = []
    for event in batch["events"]:
        event_hash = digest({"session_id": batch["session_id"], "event": event})
        old = hash_by_id.get(event["event_id"]) or hash_by_sequence.get(event["sequence"])
        if old:
            if old != event_hash:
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
    return fresh


def fold_events(adapter, run, batch, fresh, created, configured):
    """Append current bounded state, or use the shared full replay on fallback."""
    fresh_items = by_sequence([(batch["session_id"], item.payload) for item in fresh])
    row = None
    if created:
        # A run inserted by this transaction has no stored events to replay.
        state = adapter.start_state(run.coverage) if adapter.state_version else None
    elif adapter.state_version:
        row = PlaytestRunState.objects.filter(run=run).first()
        state = resumable(adapter, run, row, fresh_items)
    else:
        state = None
    appended = state is not None
    if appended:
        # Common path: the batch extends the run in sequence order; stored events stay unread.
        event_count, items = (row.event_count if row else 0), fresh_items
    else:
        # Gap fill, out-of-order batch, missing or stale state, or no incremental support.
        items = by_sequence(stored_items(run, configured["max_sequence"]) + fresh_items)
        event_count = len(items) - len(fresh_items)
    if event_count + len(fresh) > configured["max_sequence"]:
        raise IngestionError("quota_exceeded", 429, 86400)
    if appended:
        state.validate(items)
        state.summarize(items)
        has_gaps, summary = state.has_gaps, state.result()
    else:
        has_gaps, summary, state = replay(adapter.name, items, run.coverage)
    return appended, row, items, event_count, has_gaps, summary, state


def prepare_comment(run, round_, batch, configured):
    """Redact and deduplicate an allowed comment without persisting anything."""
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
    return comment, comment_hash, redacted, new_comment


def receive_batch(batch, *, origin=None):
    """Commit events, comment, derived summary and receipt as one unit, or nothing."""
    configured = limits()
    initial = (
        PlaytestRound.objects.filter(collection_id=batch["collection_id"]).values("pk", "build__project_id").first()
    )
    if initial is None:
        raise IngestionError("collection_unavailable", 404)
    # Projects get their budget row on creation; this covers older rows, committed on its own
    # so concurrent first batches never wait on the insert inside their transactions.
    PlaytestBudget.objects.get_or_create(project_id=initial["build__project_id"])
    with transaction.atomic():
        share_lock(PlaytestProject, initial["build__project_id"])
        share_lock(PlaytestRound, initial["pk"])
        project = PlaytestProject.objects.filter(pk=initial["build__project_id"]).first()
        round_ = PlaytestRound.objects.select_related("build").filter(pk=initial["pk"]).first()
        if project is None or round_ is None:
            raise IngestionError("collection_unavailable", 404)
        now = timezone.now()
        check_collection(round_, project, now, origin)
        if descriptor(round_.build.adapter).status == "retired":
            raise IngestionError("unsupported_version", 422)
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
        # The run lock serializes every batch of this run, including retries of this batch.
        run = locked_run(project, batch["run_id"])
        prior = prior_receipt(project, batch["batch_id"])
        if prior:
            return replayed(prior, now, batch_hash)
        created = False
        if run is None:
            run = create_run(project, round_, batch, now)
            created = run is not None
            if run is None:
                run = locked_run(project, batch["run_id"])
                prior = prior_receipt(project, batch["batch_id"])
                if prior:
                    return replayed(prior, now, batch_hash)
        if run.expires_at <= now:
            raise IngestionError("run_expired", 410)
        if (
            run.round_id != round_.pk
            or str(run.tester.client_id) != batch["tester_id"]
            or run.coverage != batch["coverage"]
        ):
            raise IngestionError("content_conflict", 409)
        if run.receipts.count() >= configured["max_receipts_per_run"]:
            raise IngestionError("quota_exceeded", 429, 86400)
        session, new_session = PlaytestSession.objects.get_or_create(run=run, client_id=batch["session_id"])
        if new_session and run.sessions.count() > configured["max_session_count"]:
            raise IngestionError("quota_exceeded", 429, 86400)
        fresh = fresh_events(run, session, batch)
        adapter = descriptor(round_.build.adapter)
        appended, row, items, event_count, has_gaps, summary, state = fold_events(
            adapter, run, batch, fresh, created, configured
        )
        comment, comment_hash, redacted, new_comment = prepare_comment(run, round_, batch, configured)
        byte_count = sum(item.size_bytes for item in fresh) + configured["receipt_metadata_bytes"]
        if new_comment:
            byte_count += len(canonical(comment))
        budget = PlaytestBudget.objects.get(project=project)
        # Early rejection without writes; charge_budget() below is the atomic check.
        if over_budget(budget, len(fresh), byte_count, now.date(), configured):
            raise IngestionError("quota_exceeded", 429, 86400)
        PlaytestEvent.objects.bulk_create(fresh)
        if new_comment:
            PlaytestComment.objects.create(
                run=run,
                client_id=comment["comment_id"],
                text=comment["text"],
                redacted=redacted,
                content_hash=comment_hash,
            )
        if fresh or not appended:
            if state is not None:
                run.summary = summary
                last_sequence = items[-1][1]["sequence"] if items else 0
                save_state(run, adapter, state, last_sequence, event_count + len(fresh), exists=row is not None)
            else:
                run.summary = summary
            run.has_gaps = has_gaps
            run.summary_version = adapter.summary_version
            PlaytestRun.objects.filter(pk=run.pk).update(
                has_gaps=run.has_gaps, summary=run.summary, summary_version=run.summary_version
            )
        try:
            with transaction.atomic():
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
        except IntegrityError:
            # The same batch_id was committed concurrently for another run: different content.
            raise IngestionError("content_conflict", 409) from None
        PlaytestRun.objects.filter(pk=run.pk).update(last_received_at=now)
        if not charge_budget(project, len(fresh), byte_count, now.date(), configured):
            raise IngestionError("quota_exceeded", 429, 86400)
        receipt.new_payload_bytes = byte_count - configured["receipt_metadata_bytes"]
    return receipt, True
