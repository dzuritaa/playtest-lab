"""Unchanged Awakening v1 semantics, isolated from the shared receiver."""
from ..errors import IngestionError
from ..contract import CLOCK_PARTS, LIMITS, compact
from .awakening_reporting import RunSummary, summarize_cohort

SUMMARY_VERSION = "awakening-1:1"


def validate_batch(value):
    ids, sequences = set(), set()
    previous = None
    for event in value["events"]:
        if len(compact(event)) > LIMITS["max_event_bytes"]:
            raise ValueError("event_too_large")
        if event["event_id"] in ids or event["sequence"] in sequences:
            raise ValueError("duplicate_event_in_batch")
        ids.add(event["event_id"])
        sequences.add(event["sequence"])
        clock = event["clock"]
        if clock["elapsed_ms"] != sum(clock[part] for part in CLOCK_PARTS):
            raise ValueError("clock_partition_mismatch")
        if previous:
            if event["sequence"] <= previous["sequence"]:
                raise ValueError("sequence_not_increasing")
            if any(clock[part] < previous["clock"][part] for part in (*CLOCK_PARTS, "elapsed_ms")):
                raise ValueError("clock_decreased")
            if event["game_month"] < previous["game_month"]:
                raise ValueError("game_month_decreased")
        kind = event["type"]
        if kind == "session_started" and clock["elapsed_ms"] != 0:
            raise ValueError("session_must_start_at_zero")
        if kind in ("run_started", "capture_started"):
            if event["sequence"] != 1 or clock["elapsed_ms"] != 0:
                raise ValueError("capture_must_start_at_one_and_zero")
            expected = "from_start" if kind == "run_started" else "partial"
            if value["coverage"] != expected:
                raise ValueError("coverage_mismatch")
        if kind == "run_started" and (event["phase"] != "placing" or event["game_month"] != 0):
            raise ValueError("invalid_run_start")
        if kind == "starting_region_selected" and (event["phase"] != "playing" or event["game_month"] != 0):
            raise ValueError("invalid_initial_region")
        if kind in ("action_performed", "doctrine_selected") and event["phase"] not in ("playing", "alignment", "awakening"):
            raise ValueError("action_outside_play")
        if kind == "awakening_started" and event["phase"] != "awakening":
            raise ValueError("invalid_awakening_phase")
        if kind in ("run_finished", "run_abandoned") and event["phase"] != "ended":
            raise ValueError("terminal_phase_required")
        if kind == "run_finished":
            won = event["data"]["outcome"] == "won"
            if won != (event["data"]["reason"] == "awakened"):
                raise ValueError("outcome_reason_mismatch")
            if event["data"]["reason"] == "deadline" and event["game_month"] != 224:
                raise ValueError("deadline_month_mismatch")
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
            raise IngestionError("content_conflict", 409)
        if session_id != current_session:
            if session_id in seen_sessions:
                raise IngestionError("session_conflict", 409)
            seen_sessions.add(session_id)
            current_session = session_id
        earlier = session_previous.get(session_id)
        if earlier and any(event["clock"][part] < earlier["clock"][part] for part in (*CLOCK_PARTS, "elapsed_ms")):
            raise IngestionError("session_conflict", 409)
        if previous and event["game_month"] < previous["game_month"]:
            raise IngestionError("content_conflict", 409)
        if event["sequence"] == 1:
            expected = "run_started" if coverage == "from_start" else "capture_started"
            if kind != expected:
                raise IngestionError("content_conflict", 409)
        if kind == "session_started":
            if session_id in session_starts or (earlier and earlier["type"] not in ("run_started", "capture_started")):
                raise IngestionError("session_conflict", 409)
            session_starts.add(session_id)
            mode = data["mode"]
            if mode != "resume" and (event["sequence"] != 2 or mode != ("new" if coverage == "from_start" else "partial")):
                raise IngestionError("session_conflict", 409)
            if mode == "resume" and event["sequence"] <= 2:
                raise IngestionError("session_conflict", 409)
        if kind == "phase_changed" and (phase != "alignment" or data["from_phase"] != "playing"):
            raise IngestionError("content_conflict", 409)
        if kind == "checkpoint_reached" and ((data["checkpoint"] == "first_site_ready") != (data["region"] is not None)):
            raise IngestionError("content_conflict", 409)
        if kind in ("starting_region_selected", "doctrine_selected", "awakening_started") or kind == "checkpoint_reached":
            marker = data["checkpoint"] if kind == "checkpoint_reached" else kind
            if marker in singletons:
                raise IngestionError("content_conflict", 409)
            singletons.add(marker)
        if previous and event["sequence"] == previous["sequence"] + 1:
            before = previous["phase"]
            if previous["sequence"] == 1 and kind != "session_started":
                raise IngestionError("session_conflict", 409)
            if earlier is None and kind != "session_started":
                raise IngestionError("session_conflict", 409)
            target = {"starting_region_selected": ("placing", "playing"), "awakening_started": ("alignment", "awakening")}.get(kind)
            if target and (before, phase) != target:
                raise IngestionError("content_conflict", 409)
            if kind == "phase_changed":
                if (before, phase) != ("playing", "alignment") or data["from_phase"] != before:
                    raise IngestionError("content_conflict", 409)
            elif kind not in ("starting_region_selected", "awakening_started", "run_finished", "run_abandoned") and phase != before:
                raise IngestionError("content_conflict", 409)
        terminal = kind in ("run_finished", "run_abandoned")
        session_previous[session_id] = event
        previous = event
    return bool(items and (len(items) != items[-1][1]["sequence"] or any(e["type"] == "capture_gap" for _, e in items)))
