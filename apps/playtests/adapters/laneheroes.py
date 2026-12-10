"""Lane Heroes v1: bounded events, combat state transitions and derived reports."""

from collections import Counter
from statistics import median

from ..contract import CLOCK_PARTS, LIMITS, compact
from ..errors import ContractViolation

SUMMARY_VERSION = "laneheroes-1:1"
CLOCKS = ("elapsed_ms", *CLOCK_PARTS)
PHASES = {"preparation": "Preparación", "battle": "Combate"}
HEROES = ("Protector", "Atacante", "Controlador")
TITLES = {
    "run_started": "Inicio de preparación",
    "capture_started": "Captura parcial",
    "session_started": "Inicio de sesión",
    "equipment_changed": "Equipo cambiado",
    "battle_started": "Inicio de combate",
    "wave_started": "Inicio de oleada",
    "wave_finished": "Oleada superada",
    "swap_performed": "Carriles intercambiados",
    "swap_rejected": "Intercambio rechazado",
    "ultimate_used": "Ultimate utilizado",
    "hero_fallen": "Héroe caído",
    "reward_granted": "Talismán obtenido",
    "run_finished": "Combate finalizado",
    "run_abandoned": "Abandono explícito",
    "capture_gap": "Cobertura incompleta",
    "time_checkpoint": "Registro de tiempo",
}


def zero():
    return dict.fromkeys(CLOCKS, 0)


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
        clock, kind, phase, data = event["clock"], event["type"], event["phase"], event["data"]
        if clock["elapsed_ms"] != sum(clock[key] for key in CLOCK_PARTS):
            raise ContractViolation("clock_partition_mismatch")
        if previous and (
            event["sequence"] <= previous["sequence"] or any(clock[key] < previous["clock"][key] for key in CLOCKS)
        ):
            raise ContractViolation("sequence_or_clock_decreased")
        if kind in ("run_started", "capture_started"):
            if (
                event["sequence"] != 1
                or clock["elapsed_ms"]
                or value["coverage"] != ("from_start" if kind == "run_started" else "partial")
            ):
                raise ContractViolation("invalid_capture_start")
            if kind == "run_started" and phase != "preparation":
                raise ContractViolation("invalid_run_start")
        if kind == "session_started" and clock["elapsed_ms"]:
            raise ContractViolation("session_must_start_at_zero")
        required_phase = (
            "ended"
            if kind in ("run_finished", "run_abandoned")
            else "preparation"
            if kind == "equipment_changed"
            else "battle"
            if kind
            in (
                "battle_started",
                "wave_started",
                "wave_finished",
                "swap_performed",
                "swap_rejected",
                "ultimate_used",
                "hero_fallen",
                "reward_granted",
            )
            else None
        )
        if required_phase and phase != required_phase:
            raise ContractViolation("invalid_event_phase")
        if kind == "swap_performed" and (
            data["source_hero"] == data["target_hero"] or data["from_lane"] == data["to_lane"]
        ):
            raise ContractViolation("invalid_swap")
        if (
            kind == "ultimate_used"
            and data["targets"] == 0
            and any(data[key] for key in ("damage", "shield_granted", "freeze_seconds"))
        ):
            raise ContractViolation("effect_without_target")
        if "team" in data and (
            len({h["hero"] for h in data["team"]}) != 3 or len({h["lane"] for h in data["team"]}) != 3
        ):
            raise ContractViolation("invalid_team")
        if kind == "run_finished":
            won = data["outcome"] == "won"
            if (
                won != (data["reason"] == "waves_completed")
                or (won and (data["wave"] != 3 or data["fallen_heroes"]))
                or (not won and not data["fallen_heroes"])
            ):
                raise ContractViolation("outcome_reason_mismatch")
        previous = event


def validate_stream(items, coverage):
    items = sorted(items, key=lambda item: item[1]["sequence"])
    previous = None
    sessions, current_session = set(), None
    clocks, starts, singletons, waves_started, waves_finished, ultimates = {}, set(), set(), set(), set(), set()
    terminal = False
    for session_id, event in items:
        kind, phase, data = event["type"], event["phase"], event["data"]
        if terminal:
            raise ContractViolation("content_conflict", "conflict")
        if session_id != current_session:
            if session_id in sessions:
                raise ContractViolation("session_conflict", "conflict")
            sessions.add(session_id)
            current_session = session_id
        earlier = clocks.get(session_id)
        if earlier and any(event["clock"][key] < earlier["clock"][key] for key in CLOCKS):
            raise ContractViolation("session_conflict", "conflict")
        if event["sequence"] == 1 and kind != ("run_started" if coverage == "from_start" else "capture_started"):
            raise ContractViolation("content_conflict", "conflict")
        if kind == "session_started":
            mode = data["mode"]
            if (
                session_id in starts
                or (earlier and earlier["type"] not in ("run_started", "capture_started"))
                or (
                    mode != "resume"
                    and (event["sequence"] != 2 or mode != ("new" if coverage == "from_start" else "partial"))
                )
                or (mode == "resume" and event["sequence"] <= 2)
            ):
                raise ContractViolation("session_conflict", "conflict")
            starts.add(session_id)
        if kind in ("battle_started", "reward_granted", "hero_fallen"):
            if kind in singletons:
                raise ContractViolation("content_conflict", "conflict")
            singletons.add(kind)
        if kind in ("wave_started", "wave_finished"):
            seen = waves_started if kind == "wave_started" else waves_finished
            if data["wave"] in seen:
                raise ContractViolation("content_conflict", "conflict")
            seen.add(data["wave"])
        if kind == "ultimate_used":
            if data["hero"] in ultimates:
                raise ContractViolation("content_conflict", "conflict")
            ultimates.add(data["hero"])
        if previous and event["sequence"] == previous["sequence"] + 1:
            if previous["sequence"] == 1 and kind != "session_started":
                raise ContractViolation("session_conflict", "conflict")
            if earlier is None and kind != "session_started":
                raise ContractViolation("session_conflict", "conflict")
            before = previous["phase"]
            if kind == "battle_started":
                if before != "preparation":
                    raise ContractViolation("content_conflict", "conflict")
            elif kind in ("run_finished", "run_abandoned"):
                if kind == "run_finished" and before != "battle":
                    raise ContractViolation("content_conflict", "conflict")
            elif phase != before:
                raise ContractViolation("content_conflict", "conflict")
        clocks[session_id] = event
        previous = event
        terminal = kind in ("run_finished", "run_abandoned")
    # Check wave ordering only across an uninterrupted prefix, never fill gaps by inference.
    expected_wave, in_wave = 1, False
    prefix = coverage == "from_start"
    last = 0
    for _, event in items:
        prefix = prefix and event["sequence"] == last + 1 and event["type"] != "capture_gap"
        last = event["sequence"]
        if not prefix:
            continue
        if event["type"] == "wave_started":
            if in_wave or event["data"]["wave"] != expected_wave:
                raise ContractViolation("content_conflict", "conflict")
            in_wave = True
        if event["type"] == "wave_finished":
            if not in_wave or event["data"]["wave"] != expected_wave:
                raise ContractViolation("content_conflict", "conflict")
            expected_wave += 1
            in_wave = False
        if event["type"] == "run_finished" and event["data"]["outcome"] == "won" and expected_wave != 4:
            raise ContractViolation("content_conflict", "conflict")
    return bool(items and (len(items) != items[-1][1]["sequence"] or any(e["type"] == "capture_gap" for _, e in items)))


class RunSummary:
    def __init__(self, coverage):
        self.coverage = coverage
        self.prefix = coverage == "from_start"
        self.previous = {}
        self.clock, self.unattributed = zero(), zero()
        self.phase_clocks = {phase: zero() for phase in PHASES}
        self.phase_seen, self.bounded = set(), set()
        self.sequence = self.gaps = self.capture_gaps = 0
        self.context = {}
        self.outcome, self.reason = "unfinished", None
        self.counts = Counter()
        self.ultimates = Counter()
        self.waves = []
        self.equipment = []
        self.fallen = []
        self.effects = {"damage": 0, "shield_granted": 0, "freeze_seconds": 0}

    def add(self, session_id, event):
        seq, kind, phase, data = event["sequence"], event["type"], event["phase"], event["data"]
        if seq <= self.sequence:
            raise ContractViolation("Reports require ascending distinct events")
        if seq != self.sequence + 1:
            self.gaps += seq - self.sequence - 1
            self.prefix = False
        if kind == "capture_gap":
            self.capture_gaps += 1
            self.prefix = False
        if seq == 1 and kind in ("run_started", "capture_started"):
            self.context = data
            self.equipment = data["equipment"]
        previous = self.previous.get(session_id)
        old = previous["clock"] if previous else zero()
        attributable = (
            previous
            and seq == previous["sequence"] + 1
            and previous["phase"] in PHASES
            and kind != "capture_gap"
            and previous["type"] != "capture_gap"
        )
        target = self.phase_clocks[previous["phase"]] if attributable else self.unattributed
        for key in CLOCKS:
            delta = event["clock"][key] - old[key]
            if delta < 0:
                raise ContractViolation("Session clock decreased")
            self.clock[key] += delta
            target[key] += delta
        if phase in PHASES:
            self.phase_seen.add(phase)
        if self.prefix and kind in ("battle_started", "run_finished") and previous:
            self.bounded.add(previous["phase"])
        self.previous[session_id] = event
        self.sequence = seq
        if kind == "equipment_changed":
            self.equipment = data["equipment"]
            self.counts["equipment_changes"] += 1
            self.counts["assisted_equips"] += int(data["guided"])
        if kind == "swap_performed":
            self.counts["swaps"] += 1
            self.effects["shield_granted"] += sum(data["shield_granted"])
        if kind == "swap_rejected":
            self.counts["blocked_swaps"] += 1
        if kind == "ultimate_used":
            self.ultimates[str(data["hero"])] += 1
            self.counts["no_target_ultimates"] += int(data["targets"] == 0)
            for key in self.effects:
                self.effects[key] += data[key]
        if kind == "wave_finished":
            self.waves.append(data["wave"])
        if kind == "reward_granted":
            self.counts["rewards"] += 1
        if kind == "run_finished":
            self.outcome, self.reason, self.fallen = data["outcome"], data["reason"], data["fallen_heroes"]
        if kind == "run_abandoned":
            self.outcome, self.reason = "abandoned", data["reason"]

    def result(self):
        return {
            "adapter": "laneheroes-1",
            "coverage": self.coverage,
            "context": self.context,
            "playthrough_id": self.context.get("playthrough_id"),
            "attempt": self.context.get("attempt"),
            "wins_before": self.context.get("wins_before"),
            "equipment": self.equipment,
            "outcome": self.outcome,
            "reason": self.reason,
            "fallen_heroes": self.fallen,
            "clock": self.clock,
            "unattributed_clock": self.unattributed,
            "observed_ms": self.clock["simulation_ms"] + self.clock["planning_ms"],
            "last_sequence": self.sequence,
            "sessions": len(self.previous),
            "missing_sequences": self.gaps,
            "capture_gaps": self.capture_gaps,
            "complete": self.prefix and self.outcome != "unfinished",
            "counts": dict(self.counts),
            "ultimates": dict(self.ultimates),
            "effects": self.effects,
            "waves_completed": self.waves,
            "phases": [
                {
                    "id": p,
                    "label": label,
                    "clock": self.phase_clocks[p],
                    "observed_ms": self.phase_clocks[p]["simulation_ms"] + self.phase_clocks[p]["planning_ms"],
                    "seen": p in self.phase_seen,
                    "bounded": p in self.bounded,
                }
                for p, label in PHASES.items()
            ],
        }


def summarize_cohort(reports):
    reports = list(reports)
    outcomes = Counter(r["outcome"] for r in reports)
    counts = Counter()
    for r in reports:
        counts.update(r["counts"])
    finished = [r for r in reports if r["outcome"] in ("won", "lost")]
    return {
        "adapter": "laneheroes-1",
        "runs": len(reports),
        "testers": len({r["tester_id"] for r in reports}),
        "playthroughs": len({(r["tester_id"], r["playthrough_id"]) for r in reports if r["playthrough_id"]}),
        "finished": len(finished),
        "unfinished": outcomes["unfinished"],
        "abandoned": outcomes["abandoned"],
        "incomplete": sum(not r["complete"] for r in reports),
        "finished_incomplete": sum(not r["complete"] for r in finished),
        "finished_median_ms": median(r["observed_ms"] for r in finished) if finished else None,
        "outcomes": [
            {"id": k, "label": label, "count": outcomes[k]}
            for k, label in (
                ("won", "Victoria"),
                ("lost", "Derrota"),
                ("abandoned", "Abandono explícito"),
                ("unfinished", "Sin final confirmado"),
            )
        ],
        **{
            key: counts[key]
            for key in (
                "swaps",
                "blocked_swaps",
                "no_target_ultimates",
                "assisted_equips",
                "rewards",
                "equipment_changes",
            )
        },
    }
