"""Transactional receipt of immutable, bounded event batches.

Lock order (see docs/ingestion.md): project row FOR SHARE, round row FOR SHARE,
run row FOR UPDATE, then the project budget row by one conditional UPDATE as the
last write. A new participant in a capped round is counted under that lock.
Maintenance (purge, rebuild, reconcile, import) takes the project row FOR
UPDATE first, so it never overlaps a batch of the same project.
"""

from dataclasses import dataclass
import hashlib
import json

from django.db import IntegrityError, connection, transaction
from django.db.models import Case, F, Q, Value, When
from django.utils import timezone

from .adapters import descriptor
from .adapters.state import StateMismatch
from .cloud.policy import participant_limit
from .collection import collection_error
from .comments import redact
from .contract import InvalidJSON, compact, depth, validate_bytes
from .contract_limits import LIMITS
from .contract_limits import six_months_after as six_months_after
from .erasure_keys import tester_erasure_hash
from .errors import ContractViolation, IngestionError
from .models import (
    PlaytestBudget,
    PlaytestComment,
    PlaytestErasure,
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
from .replay import (
    MAX_INLINE_REPLAY_EVENTS,
    by_sequence,
    canonical,
    digest,
    normalized,
    replay,
    save_state,
    stored_items,
)

_UNSET = object()


def load_batch(raw, *, allow_retired=False):
    try:
        configured = limits()
        if len(raw) > configured["max_body_bytes"]:
            raise IngestionError("payload_too_large", 413)
        batch = validate_bytes(raw, allow_retired=allow_retired)
        if any(len(compact(event)) > configured["max_event_bytes"] for event in batch["events"]):
            raise IngestionError("payload_too_large", 413)
        if configured["max_json_depth"] < LIMITS["max_json_depth"] and depth(batch) > configured["max_json_depth"]:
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


def check_collection(round_, project, now, origin):
    if (round_.require_browser_origin and not origin) or (origin and origin != round_.browser_origin):
        raise IngestionError("origin_denied", 403)
    error = collection_error(round_, project=project, now=now)
    if error:
        raise error


def check_erasure(round_, batch, now):
    if PlaytestErasure.objects.filter(
        round_id=round_.pk, tester_hash=tester_erasure_hash(round_.pk, batch["tester_id"]), expires_at__gt=now
    ).exists():
        raise IngestionError("tester_erased", 410)


def check_identity(round_, batch):
    """The batch must name this round, its build and adapter, and the build's ruleset."""
    if (
        str(round_.pk) != batch["round_id"]
        or str(round_.build_id) != batch["build_id"]
        or round_.build.adapter != batch["adapter"]
    ):
        raise IngestionError("collection_unavailable", 404)
    adapter = descriptor(batch["adapter"])
    for event in batch["events"]:
        ruleset = adapter.ruleset_of(event)
        if ruleset is not None and ruleset != round_.build.ruleset:
            raise IngestionError("unsupported_version", 422)
    if batch["adapter"] == "standard-1":
        from playtest_lab.definitions import validate_events

        try:
            validate_events(round_.build.telemetry_definition, batch["events"])
        except ValueError as exc:
            raise IngestionError("schema_invalid", 422) from exc


def check_budget(project_id, configured, now, *, batch, budget=_UNSET):
    """Reject exhausted tenants before rate admission; charge_budget still checks atomically.

    This unlocked snapshot intentionally avoids holding a project-wide lock through
    validation. Concurrent admissions are finally bounded by the conditional charge.
    """
    if budget is _UNSET:
        budget = PlaytestBudget.objects.filter(project_id=project_id).first()
    if budget is None:
        return
    daily_events, daily_bytes = (budget.daily_events, budget.daily_bytes) if budget.quota_day == now.date() else (0, 0)
    if (
        daily_events >= configured["max_project_events_per_day"]
        or daily_bytes >= configured["max_project_payload_bytes_per_day"]
        or budget.retained_events >= configured["max_project_retained_events"]
        or budget.retained_bytes >= configured["max_project_retained_payload_bytes"]
    ):
        # A receipt is a zero-charge retry. Resolve it under the normal ingestion
        # locks afterwards; a changed hash is still a conflict at a full quota.
        prior = prior_receipt(project_id, batch["batch_id"])
        if prior is not None:
            replayed(prior, now, digest(batch))
            return
        raise IngestionError("quota_exceeded", 429, 86400)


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
    return Accepted(prior, False)


def create_run(project, round_, batch, now):
    """Return the inserted run (None on a race) and whether this is a new tester."""
    tester, new_tester = PlaytestTester.objects.get_or_create(round=round_, client_id=batch["tester_id"])
    try:
        with transaction.atomic():
            run = PlaytestRun.objects.create(
                project=project,
                round=round_,
                tester=tester,
                client_id=batch["run_id"],
                coverage=batch["coverage"],
                first_received_at=now,
                expires_at=six_months_after(now),
            )
    except IntegrityError:
        return None, False
    return run, new_tester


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
    is held until commit, including any check for a newly admitted participant.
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


def event_row(run, session, session_id, event):
    """The stored form of one contract-valid event: normalized payload, size and content hash."""
    norm = normalized(event)
    raw_event = compact(norm)
    content_hash = hashlib.sha256(
        b'{"event":' + raw_event + b',"session_id":' + compact(str(session_id)) + b"}"
    ).hexdigest()
    return PlaytestEvent(
        run=run,
        session=session,
        client_id=event["event_id"],
        sequence=event["sequence"],
        content_hash=content_hash,
        payload=norm,
        size_bytes=len(raw_event),
    )


def fresh_events(run, session, batch, *, created=False):
    """Deduplicate only IDs/sequences mentioned in this batch, rejecting changed content."""
    session_id = batch["session_id"]
    if created:
        return [event_row(run, session, session_id, event) for event in batch["events"]]
    hash_by_id, hash_by_sequence = stored_matches(run, batch["events"])
    fresh = []
    for event in batch["events"]:
        row = event_row(run, session, session_id, event)
        old = hash_by_id.get(event["event_id"]) or hash_by_sequence.get(event["sequence"])
        if old:
            if old != row.content_hash:
                raise IngestionError("content_conflict", 409)
        else:
            fresh.append(row)
    return fresh


def stored_count(run, row):
    """Stored events of a run: from current state when present, else one indexed COUNT."""
    return row.event_count if row is not None else run.events.count()


def fold_events(adapter, run, batch, fresh, created, configured):
    """Fold the batch into the run's summary and state with bounded work.

    Returns (appended, row, items, event_count, outcome). ``outcome`` is
    (has_gaps, summary, state), or None when the replay is deferred to maintenance.
    """
    fresh_items = by_sequence([(batch["session_id"], item.payload) for item in fresh])
    row = None
    if created:
        # A run inserted by this transaction has no stored events: the batch is the whole run.
        state = adapter.start_state(run.coverage) if adapter.state_version else None
        event_count = 0
    else:
        if adapter.state_version:
            row = PlaytestRunState.objects.filter(run=run).first()
        state = resumable(adapter, run, row, fresh_items)
        event_count = stored_count(run, row)
    if event_count + len(fresh) > configured["max_sequence"]:
        raise IngestionError("quota_exceeded", 429, 86400)
    if state is not None:
        # Common path: the batch extends the run in sequence order; stored events stay unread.
        state.validate(fresh_items)
        state.summarize(fresh_items)
        return True, row, fresh_items, event_count, (state.has_gaps, state.result(), state)
    if created:
        return True, row, fresh_items, event_count, replay(adapter.name, fresh_items, run.coverage)
    # Gap fill, out-of-order batch, missing or stale state, or no incremental support.
    if event_count > MAX_INLINE_REPLAY_EVENTS:
        # Bounded request work: keep the contract-valid events, replay in maintenance.
        return False, row, fresh_items, event_count, None
    items = by_sequence(stored_items(run, configured["max_sequence"]) + fresh_items)
    return False, row, items, event_count, replay(adapter.name, items, run.coverage)


def redacted_comment(comment, configured):
    """The stored form of a wire comment: contact data redacted, within the configured length."""
    text, redacted = redact(comment["text"])
    # Redaction markers can lengthen text; keep within the deployment's tightened limit.
    return {**comment, "text": text[: configured["max_comment_characters"]]}, redacted


def prepare_comment(run, round_, batch, configured, *, created=False):
    """Redact and deduplicate an allowed comment without persisting anything."""
    # Acknowledge disabled comments by dropping them, so legacy clients do not retry.
    comment = batch.get("comment") if round_.comments_enabled else None
    redacted = False
    comment_hash = digest(comment) if comment else ""
    if comment:
        comment, redacted = redacted_comment(comment, configured)
    new_comment = False
    if comment:
        if created:
            new_comment = True
        else:
            old = run.comments.filter(client_id=comment["comment_id"]).first()
            if old and (old.content_hash != comment_hash if old.content_hash else old.text != comment["text"]):
                raise IngestionError("content_conflict", 409)
            if not old:
                if run.comments.count() >= configured["max_comments_per_run"]:
                    raise IngestionError("quota_exceeded", 429, 86400)
                new_comment = True
    return comment, comment_hash, redacted, new_comment


@dataclass(frozen=True)
class Accepted:
    receipt: PlaytestReceipt
    created: bool
    new_payload_bytes: int = 0


def receive_batch(batch, *, origin=None, round_id=None, project_id=None, verified_build_id=None) -> Accepted:
    """Commit events, comment, derived summary and receipt as one unit, or nothing."""
    if round_id is None or project_id is None:
        initial = (
            PlaytestRound.objects.filter(collection_id=batch["collection_id"]).values("pk", "build__project_id").first()
        )
        if initial is None:
            raise IngestionError("collection_unavailable", 404)
        round_id = initial["pk"]
        project_id = initial["build__project_id"]
    with transaction.atomic():
        share_lock(PlaytestProject, project_id)
        share_lock(PlaytestRound, round_id)
        rounds = PlaytestRound.objects.select_related("build__project__ingestion_budget").defer("label_canonical")
        if verified_build_id is not None:
            rounds = rounds.defer("build__telemetry_definition")
        round_ = rounds.filter(pk=round_id, build__project_id=project_id).first()
        if round_ is None:
            raise IngestionError("collection_unavailable", 404)
        project = round_.build.project
        now = timezone.now()
        check_collection(round_, project, now, origin)
        if descriptor(round_.build.adapter).status == "retired":
            raise IngestionError("unsupported_version", 422)
        if verified_build_id is None or round_.build_id != verified_build_id:
            check_identity(round_, batch)
        check_erasure(round_, batch, now)
        configured = limits(project)
        try:
            budget = project.ingestion_budget
        except PlaytestBudget.DoesNotExist:
            budget, _ = PlaytestBudget.objects.get_or_create(project=project)
        batch_hash = digest(batch)
        # The run lock serializes every batch of this run, including retries of this batch.
        run = locked_run(project, batch["run_id"])
        prior = prior_receipt(project, batch["batch_id"])
        if prior:
            return replayed(prior, now, batch_hash)
        created = new_tester = False
        if run is None:
            run, new_tester = create_run(project, round_, batch, now)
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
        if not created and run.receipts.count() >= configured["max_receipts_per_run"]:
            raise IngestionError("quota_exceeded", 429, 86400)
        if created:
            session = PlaytestSession.objects.create(run=run, client_id=batch["session_id"])
        else:
            session, new_session = PlaytestSession.objects.get_or_create(run=run, client_id=batch["session_id"])
            if new_session and run.sessions.count() > configured["max_session_count"]:
                raise IngestionError("quota_exceeded", 429, 86400)
        fresh = fresh_events(run, session, batch, created=created)
        adapter = descriptor(round_.build.adapter)
        appended, row, items, event_count, outcome = fold_events(adapter, run, batch, fresh, created, configured)
        comment, comment_hash, redacted, new_comment = prepare_comment(run, round_, batch, configured, created=created)
        byte_count = sum(item.size_bytes for item in fresh) + configured["receipt_metadata_bytes"]
        if new_comment:
            byte_count += len(canonical(comment))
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
        run_updates = {"last_received_at": now}
        if outcome is None:
            if fresh:
                run_updates.update(summary={}, summary_version="")
                PlaytestRunState.objects.filter(run=run).delete()
        elif fresh or not appended:
            has_gaps, summary, state = outcome
            if state is not None:
                last_sequence = items[-1][1]["sequence"] if items else 0
                save_state(run, adapter, state, last_sequence, event_count + len(fresh), exists=row is not None)
            run_updates.update(
                has_gaps=has_gaps,
                summary=summary,
                summary_version=adapter.summary_version,
                rebuild_failed_at=None,
                rebuild_error="",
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
        PlaytestRun.objects.filter(pk=run.pk).update(**run_updates)
        cap = participant_limit(round_) if new_tester else None
        if not charge_budget(project, len(fresh), byte_count, now.date(), configured):
            raise IngestionError("quota_exceeded", 429, 86400)
        # The budget UPDATE serializes commits. Under READ COMMITTED this next
        # statement sees the previous holder's tester as well as our own.
        if cap is not None and round_.testers.count() > cap:
            raise IngestionError("quota_exceeded", 429, 86400)
    return Accepted(receipt, True, byte_count - configured["receipt_metadata_bytes"])
