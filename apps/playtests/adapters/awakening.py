"""Unchanged Awakening v1 semantics, isolated from the shared receiver."""

from ..contract_limits import CLOCK_PARTS, LIMITS, compact
from ..errors import ContractViolation
from .awakening_reporting import RunSummary as RunSummary
from .awakening_reporting import summarize_cohort as summarize_cohort
from .state import StreamFold

SUMMARY_VERSION = "awakening-1:3"
TEMPLATE_LIBRARY = "apps.playtests.adapters.awakening_tags"


def ruleset_of(event):
    if event.get("type") not in ("run_started", "capture_started"):
        return None
    data = event.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("ruleset"), str):
        raise ContractViolation("missing_ruleset")
    return data["ruleset"]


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


class StreamValidator(StreamFold):
    """Run-wide invariants, resumable after any prefix of the sequence-ordered stream."""

    def __init__(self, coverage):
        super().__init__(coverage)
        self.seen_sessions, self.current_session = set(), None
        self.session_previous, self.session_starts = {}, set()
        self.singletons = set()
        self.previous = None
        self.terminal = False

    def feed(self, items):
        coverage = self.coverage
        seen_sessions, session_previous = self.seen_sessions, self.session_previous
        session_starts, singletons = self.session_starts, self.singletons
        for session_id, event in items:
            previous = self.previous
            kind, phase, data = event["type"], event["phase"], event["data"]
            if self.terminal:
                raise ContractViolation("content_conflict", "conflict")
            if session_id != self.current_session:
                if session_id in seen_sessions:
                    raise ContractViolation("session_conflict", "conflict")
                seen_sessions.add(session_id)
                self.current_session = session_id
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
                if session_id in session_starts or (
                    earlier and earlier["type"] not in ("run_started", "capture_started")
                ):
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
            self.terminal = kind in ("run_finished", "run_abandoned")
            session_previous[session_id] = event
            self.previous = event
        super().feed(items)


def validate_stream(items, coverage):
    """Reconcile at most 20,000 events of one run, including late gap fills."""
    validator = StreamValidator(coverage)
    validator.feed(sorted(items, key=lambda item: item[1]["sequence"]))
    return validator.incomplete()


def check_fixtures(manifest, folder, validate_file):
    """Offline self-test hook (contracts/playtests/validate.py) for the v1 reference fixtures.

    Returns the number of rejected mutation cases, or None for manifests without the
    v1 known stream (awakening-2 shares this module).
    """
    if "expected_stream" not in manifest:
        return None
    from copy import deepcopy

    from ..contract import validate_bytes

    original = validate_file(folder / "new-run.json")
    mutations = []

    def case(name, mutate):
        changed = deepcopy(original)
        mutate(changed)
        mutations.append((name, compact(changed)))

    case("unsupported-version", lambda x: x.update(schema_version="2.0"))
    case("unknown-top-level", lambda x: x.update(email="test@example.invalid"))
    case("unknown-event-field", lambda x: x["events"][0].update(extra=True))
    case("invalid-difficulty", lambda x: x["events"][0]["data"].update(difficulty="expert"))
    case("invalid-region", lambda x: x["events"][2]["data"].update(region="moon"))
    case("missing-field", lambda x: x.pop("tester_id"))
    case("negative-clock", lambda x: x["events"][0]["clock"].update(simulation_ms=-1))
    case("clock-mismatch", lambda x: x["events"][0]["clock"].update(elapsed_ms=1))
    case("negative-spend", lambda x: x["events"][3]["data"]["spent"].update(influence=-30))
    case("duplicate-sequence", lambda x: x["events"][1].update(sequence=1))
    case("duplicate-id", lambda x: x["events"][1].update(event_id=x["events"][0]["event_id"]))
    case("unordered-events", lambda x: x["events"].reverse())
    case("clock-reversal", lambda x: x["events"][-1].update(clock=x["events"][0]["clock"]))
    case("wrong-coverage", lambda x: x.update(coverage="partial"))
    case("invalid-session-start", lambda x: x["events"][1]["clock"].update(elapsed_ms=1, planning_ms=1))
    case("too-many-events", lambda x: x.update(events=x["events"] * 13))
    case("invalid-uuid", lambda x: x.update(run_id="not-a-uuid"))
    case("seed-too-long", lambda x: x["events"][0]["data"].update(seed="x" * 65))
    case("action-before-placement", lambda x: x["events"][3].update(phase="placing"))
    case("comment-too-long", lambda x: x.update(comment={"comment_id": x["batch_id"], "text": "x" * 1001}))
    case("comment-without-id", lambda x: x.update(comment={"text": "example"}))
    for name, raw in mutations:
        try:
            validate_bytes(raw, allow_retired=True)
        except (ValueError, RecursionError):
            continue
        raise AssertionError(f"Invalid input accepted: {name}")
    # Check known timing/choices across two sessions. This is not a receiver simulation.
    batches = [validate_file(folder / name) for name in manifest["ordered_stream"]]
    events = [event for batch in batches for event in batch["events"]]
    assert [event["sequence"] for event in events] == list(range(1, 11))
    clocks = [batch["events"][-1]["clock"] for batch in batches]
    observed = {
        "distinct_runs": len({b["run_id"] for b in batches}),
        "distinct_sessions": len({b["session_id"] for b in batches}),
        "events": len(events),
        "difficulty": events[0]["data"]["difficulty"],
        "initial_region": events[2]["data"]["region"],
        "first_action": next(e["data"]["action"] for e in events if e["type"] == "action_performed"),
        "spent": spending(events),
        "simulation_ms": sum(c["simulation_ms"] for c in clocks),
        "planning_ms": sum(c["planning_ms"] for c in clocks),
        "foreground_ms": sum(c["simulation_ms"] + c["planning_ms"] for c in clocks),
        "background_ms": sum(c["background_ms"] for c in clocks),
        "result": events[-1]["data"]["reason"],
    }
    assert observed == manifest["expected_stream"], "Known stream totals changed"
    reference = manifest["reference_stream"]
    source_events = [e for name in reference["batches"] for e in validate_file(folder / name)["events"]]
    assert spending(source_events) == reference["expected_spent"], "Reference spending disagrees with engine export"
    assert source_events[-1]["data"]["outcome"] == reference["expected_result"]
    return len(mutations)


def spending(events):
    return {
        key: sum(event["data"].get("spent", {}).get(key, 0) for event in events)
        for key in ("influence", "dread", "followers")
    }
