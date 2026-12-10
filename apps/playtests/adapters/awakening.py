"""Unchanged Awakening v1 semantics, isolated from the shared receiver."""

from ..contract import CLOCK_PARTS, LIMITS, compact
from ..errors import ContractViolation
from .awakening_reporting import RunSummary as RunSummary
from .awakening_reporting import summarize_cohort as summarize_cohort

SUMMARY_VERSION = "awakening-1:1"


def validate_batch(value):
    ids, sequences = set(), set()
    previous = None
    for event in value["events"]:
        if len(compact(event)) > LIMITS["max_event_bytes"]:
            raise ContractViolation("event_too_large", "too_large")
        if event["event_id"] in ids or event["sequence"] in sequences:
            raise ContractViolation("duplicate_event_in_batch")
        ids.add(event["event_id"])
        sequences.add(event["sequence"])
        clock = event["clock"]
        if clock["elapsed_ms"] != sum(clock[part] for part in CLOCK_PARTS):
            raise ContractViolation("clock_partition_mismatch")
        if previous:
            if event["sequence"] <= previous["sequence"]:
                raise ContractViolation("sequence_not_increasing")
            if any(clock[part] < previous["clock"][part] for part in (*CLOCK_PARTS, "elapsed_ms")):
                raise ContractViolation("clock_decreased")
            if event["game_month"] < previous["game_month"]:
                raise ContractViolation("game_month_decreased")
        kind = event["type"]
        if kind == "session_started" and clock["elapsed_ms"] != 0:
            raise ContractViolation("session_must_start_at_zero")
        if kind in ("run_started", "capture_started"):
            if event["sequence"] != 1 or clock["elapsed_ms"] != 0:
                raise ContractViolation("capture_must_start_at_one_and_zero")
            expected = "from_start" if kind == "run_started" else "partial"
            if value["coverage"] != expected:
                raise ContractViolation("coverage_mismatch")
        if kind == "run_started" and (event["phase"] != "placing" or event["game_month"] != 0):
            raise ContractViolation("invalid_run_start")
        if kind == "starting_region_selected" and (event["phase"] != "playing" or event["game_month"] != 0):
            raise ContractViolation("invalid_initial_region")
        if kind in ("action_performed", "doctrine_selected") and event["phase"] not in (
            "playing",
            "alignment",
            "awakening",
        ):
            raise ContractViolation("action_outside_play")
        if kind == "awakening_started" and event["phase"] != "awakening":
            raise ContractViolation("invalid_awakening_phase")
        if kind in ("run_finished", "run_abandoned") and event["phase"] != "ended":
            raise ContractViolation("terminal_phase_required")
        if kind == "run_finished":
            won = event["data"]["outcome"] == "won"
            if won != (event["data"]["reason"] == "awakened"):
                raise ContractViolation("outcome_reason_mismatch")
            if event["data"]["reason"] == "deadline" and event["game_month"] != 224:
                raise ContractViolation("deadline_month_mismatch")
        previous = event


def validate_stream(items, coverage):
    """Reconcile at most 20,000 events of one run, including late gap fills."""
    items = sorted(items, key=lambda item: item[1]["sequence"])
    seen_sessions, current_session = set(), None
    session_previous, session_starts = {}, set()
    singletons = set()
    previous = None
    terminal = False
    for session_id, event in items:
        kind, phase, data = event["type"], event["phase"], event["data"]
        if terminal:
            raise ContractViolation("content_conflict", "conflict")
        if session_id != current_session:
            if session_id in seen_sessions:
                raise ContractViolation("session_conflict", "conflict")
            seen_sessions.add(session_id)
            current_session = session_id
        earlier = session_previous.get(session_id)
        if earlier and any(event["clock"][part] < earlier["clock"][part] for part in (*CLOCK_PARTS, "elapsed_ms")):
            raise ContractViolation("session_conflict", "conflict")
        if previous and event["game_month"] < previous["game_month"]:
            raise ContractViolation("content_conflict", "conflict")
        if event["sequence"] == 1:
            expected = "run_started" if coverage == "from_start" else "capture_started"
            if kind != expected:
                raise ContractViolation("content_conflict", "conflict")
        if kind == "session_started":
            if session_id in session_starts or (earlier and earlier["type"] not in ("run_started", "capture_started")):
                raise ContractViolation("session_conflict", "conflict")
            session_starts.add(session_id)
            mode = data["mode"]
            if mode != "resume" and (
                event["sequence"] != 2 or mode != ("new" if coverage == "from_start" else "partial")
            ):
                raise ContractViolation("session_conflict", "conflict")
            if mode == "resume" and event["sequence"] <= 2:
                raise ContractViolation("session_conflict", "conflict")
        if kind == "phase_changed" and (phase != "alignment" or data["from_phase"] != "playing"):
            raise ContractViolation("content_conflict", "conflict")
        if kind == "checkpoint_reached" and (
            (data["checkpoint"] == "first_site_ready") != (data["region"] is not None)
        ):
            raise ContractViolation("content_conflict", "conflict")
        if (
            kind in ("starting_region_selected", "doctrine_selected", "awakening_started")
            or kind == "checkpoint_reached"
        ):
            marker = data["checkpoint"] if kind == "checkpoint_reached" else kind
            if marker in singletons:
                raise ContractViolation("content_conflict", "conflict")
            singletons.add(marker)
        if previous and event["sequence"] == previous["sequence"] + 1:
            before = previous["phase"]
            if previous["sequence"] == 1 and kind != "session_started":
                raise ContractViolation("session_conflict", "conflict")
            if earlier is None and kind != "session_started":
                raise ContractViolation("session_conflict", "conflict")
            target = {
                "starting_region_selected": ("placing", "playing"),
                "awakening_started": ("alignment", "awakening"),
            }.get(kind)
            if target and (before, phase) != target:
                raise ContractViolation("content_conflict", "conflict")
            if kind == "phase_changed":
                if (before, phase) != ("playing", "alignment") or data["from_phase"] != before:
                    raise ContractViolation("content_conflict", "conflict")
            elif (
                kind not in ("starting_region_selected", "awakening_started", "run_finished", "run_abandoned")
                and phase != before
            ):
                raise ContractViolation("content_conflict", "conflict")
        terminal = kind in ("run_finished", "run_abandoned")
        session_previous[session_id] = event
        previous = event
    return bool(items and (len(items) != items[-1][1]["sequence"] or any(e["type"] == "capture_gap" for _, e in items)))
