"""Summaries of received observations, ordered by run sequence (not arrival time).

Session clocks are cumulative. Totals sum each session's last counters; phase
allocation uses only adjacent observations. Unattributed time stays explicit.
"""

from collections import Counter
from statistics import median

from ..errors import ContractViolation

CLOCKS = ("elapsed_ms", "simulation_ms", "planning_ms", "background_ms", "excluded_ms")
PHASES = {
    "placing": "Preparación inicial",
    "playing": "Expansión",
    "alignment": "Alineación",
    "awakening": "Rito final",
}
DIFFICULTIES = {"easy": "Fácil", "normal": "Normal", "hard": "Difícil"}
REGIONS = {
    "north_america": "Norteamérica",
    "latin_america": "Latinoamérica",
    "europe": "Europa",
    "africa": "África",
    "middle_east": "Medio Oriente",
    "south_asia": "Asia del Sur",
    "east_asia": "Asia Oriental",
    "oceania": "Oceanía",
}
ACTIONS = {
    "recruit": "Reclutar",
    "expand": "Expandir",
    "sacrifice": "Sacrificar",
    "reveal": "Revelar culto",
    "hide": "Ocultar culto",
    "conceal": "Ocultar evidencia",
    "manifest": "Manifestación",
    "prepare": "Preparar sitio",
    "counter": "Obstruir amenaza",
    "scatter": "Dispersar célula",
    "silence": "Silenciar testigos",
    "exploit": "Aprovechar oportunidad",
    "convert": "Convertir figura",
    "reveal_figure": "Revelar figura",
    "bury": "Enterrar el registro",
    "restore": "Restaurar el sitio",
}
DOCTRINES = {"recruitment": "Reclutamiento", "infiltration": "Infiltración", "terror": "Terror"}
OUTCOMES = {
    "won": "Victoria",
    "lost": "Derrota",
    "abandoned": "Abandono explícito",
    "unfinished": "Sin final confirmado",
}


def clock_zero():
    return dict.fromkeys(CLOCKS, 0)


def spent_zero():
    return dict.fromkeys(("influence", "dread", "followers"), 0)


def usage_key(row):
    return row["kind"], row["action"], row["region"]


class RunSummary:
    def __init__(self, coverage):
        self.coverage = coverage
        self.previous = {}
        self.prefix = coverage == "from_start"
        self.sequence = 0
        self.gaps = 0
        self.capture_gaps = 0
        self.difficulty = self.seed = self.starting_region = self.first_action = self.doctrine = None
        self.first_action_seen = False
        self.outcome = "unfinished"
        self.reason = None
        self.clock = clock_zero()
        self.unattributed = clock_zero()
        self.phase_clocks = {phase: clock_zero() for phase in PHASES}
        self.phase_seen = set()
        self.entered = set()
        self.bounded = set()
        self.usage = {}
        self.spent = spent_zero()
        self.last_month = None
        self.checkpoints = []

    def add(self, session_id, event):
        sequence, kind, phase = event["sequence"], event["type"], event["phase"]
        if sequence <= self.sequence:
            raise ContractViolation("Reports require distinct events in ascending sequence")
        if sequence != self.sequence + 1:
            self.gaps += sequence - self.sequence - 1
            self.prefix = False
        if kind == "capture_gap":
            self.capture_gaps += 1
            self.prefix = False
        if sequence == 1 and kind in ("run_started", "capture_started"):
            self.difficulty = event["data"].get("difficulty")
            self.seed = event["data"].get("seed")
            if kind == "run_started" and self.prefix:
                self.entered.add("placing")
        self.sequence = sequence
        self.last_month = event["game_month"]
        if phase in PHASES:
            self.phase_seen.add(phase)
        previous = self.previous.get(session_id)
        prior_clock = previous["clock"] if previous else clock_zero()
        delta = {key: event["clock"][key] - prior_clock[key] for key in CLOCKS}
        if any(value < 0 for value in delta.values()):
            raise ContractViolation("Session clock decreased")
        allocate = (
            previous
            and sequence == previous["sequence"] + 1
            and previous["phase"] in PHASES
            and kind != "capture_gap"
            and previous["type"] != "capture_gap"
        )
        destination = self.phase_clocks[previous["phase"]] if allocate else self.unattributed
        for key in CLOCKS:
            self.clock[key] += delta[key]
            destination[key] += delta[key]
        self.previous[session_id] = event
        data = event["data"]
        transitions = {
            "starting_region_selected": ("placing", "playing"),
            "phase_changed": ("playing", "alignment"),
            "awakening_started": ("alignment", "awakening"),
        }
        if kind in transitions:
            source, target = transitions[kind]
            if self.prefix and source in self.entered:
                self.bounded.add(source)
            self.entered.add(target)
        if kind == "starting_region_selected":
            self.starting_region = data["region"]
        if kind == "action_performed" and not self.first_action_seen:
            self.first_action_seen = True
            if self.prefix:
                self.first_action = data["action"]
        if kind == "doctrine_selected":
            self.doctrine = data["doctrine"]
        if kind in ("run_finished", "run_abandoned"):
            self.outcome = data["outcome"] if kind == "run_finished" else "abandoned"
            self.reason = data["reason"]
            if self.prefix and previous and previous["phase"] in self.entered:
                self.bounded.add(previous["phase"])
        if kind == "checkpoint_reached":
            self.checkpoints.append(
                {
                    "checkpoint": data["checkpoint"],
                    "region": data.get("region"),
                    "sequence": sequence,
                    "game_month": event["game_month"],
                }
            )
        if "spent" in data:
            action = (
                data.get("action")
                or ("talent:" + data["talent"] if "talent" in data else None)
                or ("doctrine:" + data["doctrine"] if "doctrine" in data else "awakening")
            )
            row = {"kind": kind, "action": action, "region": data.get("region"), "count": 0, "spent": spent_zero()}
            key = usage_key(row)
            row = self.usage.setdefault(key, row)
            row["count"] += 1
            for resource, value in data["spent"].items():
                row["spent"][resource] += value
                self.spent[resource] += value

    def result(self):
        observed_ms = self.clock["simulation_ms"] + self.clock["planning_ms"]
        return {
            "coverage": self.coverage,
            "difficulty": self.difficulty,
            "seed": self.seed,
            "starting_region": self.starting_region,
            "first_action": self.first_action,
            "doctrine": self.doctrine,
            "outcome": self.outcome,
            "reason": self.reason,
            "clock": self.clock,
            "observed_ms": observed_ms,
            "unattributed_clock": self.unattributed,
            "sessions": len(self.previous),
            "last_sequence": self.sequence,
            "last_month": self.last_month,
            "missing_sequences": self.gaps,
            "capture_gaps": self.capture_gaps,
            "complete": self.prefix and self.outcome != "unfinished",
            "spent": self.spent,
            "phases": [
                {
                    "id": phase,
                    "label": label,
                    "clock": self.phase_clocks[phase],
                    "observed_ms": self.phase_clocks[phase]["simulation_ms"] + self.phase_clocks[phase]["planning_ms"],
                    "seen": phase in self.phase_seen,
                    "bounded": phase in self.bounded,
                }
                for phase, label in PHASES.items()
            ],
            "usage": sorted(self.usage.values(), key=lambda row: (-row["count"], row["action"], row["region"] or "")),
            "checkpoints": self.checkpoints,
        }


def summarize_run(events, coverage):
    summary = RunSummary(coverage)
    for session_id, event in events:
        summary.add(session_id, event)
    return summary.result()


def summarize_cohort(reports):
    reports = list(reports)
    choices = {}
    for key, labels in (
        ("difficulty", DIFFICULTIES),
        ("starting_region", REGIONS),
        ("first_action", ACTIONS),
        ("doctrine", DOCTRINES),
    ):
        counts = Counter(report[key] for report in reports)
        choices[key] = [
            {
                "id": value,
                "label": labels.get(value, "Desconocido"),
                "count": count,
                "percent": round(count / len(reports) * 100),
            }
            for value, count in counts.most_common()
        ]
    usage = {}
    phases = [
        {"id": phase, "label": label, "observed_ms": 0, "runs_observed": 0, "runs_bounded": 0}
        for phase, label in PHASES.items()
    ]
    totals = clock_zero()
    spent = spent_zero()
    for report in reports:
        for key in CLOCKS:
            totals[key] += report["clock"][key]
        for key in spent:
            spent[key] += report["spent"][key]
        for target, source in zip(phases, report["phases"]):
            target["observed_ms"] += source["observed_ms"]
            target["runs_observed"] += source["seen"]
            target["runs_bounded"] += source["bounded"]
        for source in report["usage"]:
            row = usage.setdefault(
                usage_key(source),
                {
                    "kind": source["kind"],
                    "action": source["action"],
                    "region": source["region"],
                    "count": 0,
                    "runs": 0,
                    "spent": spent_zero(),
                },
            )
            row["count"] += source["count"]
            row["runs"] += 1
            for resource in row["spent"]:
                row["spent"][resource] += source["spent"][resource]
    outcomes = Counter(report["outcome"] for report in reports)
    finished = [report for report in reports if report["outcome"] in ("won", "lost")]
    return {
        "runs": len(reports),
        "testers": len({report["tester_id"] for report in reports}),
        "outcomes": [{"id": key, "label": label, "count": outcomes[key]} for key, label in OUTCOMES.items()],
        "finished": len(finished),
        "unfinished": outcomes["unfinished"],
        "abandoned": outcomes["abandoned"],
        "incomplete": sum(not report["complete"] for report in reports),
        "finished_incomplete": sum(not report["complete"] for report in finished),
        "finished_median_ms": median(report["observed_ms"] for report in finished) if finished else None,
        "clock": totals,
        "spent": spent,
        "choices": choices,
        "phases": phases,
        "unattributed_ms": sum(
            report["unattributed_clock"]["simulation_ms"] + report["unattributed_clock"]["planning_ms"]
            for report in reports
        ),
        "usage": sorted(usage.values(), key=lambda row: (-row["count"], row["action"], row["region"] or "")),
    }
