"""Annual state and threat decisions; older adapters retain their summaries."""

from collections import Counter, defaultdict
from statistics import median

from ..errors import ContractViolation
from . import awakening
from .awakening_reporting import RunSummary as BaseSummary
from .awakening_reporting import summarize_cohort as base_cohort

SUMMARY_VERSION = "awakening-3:1"
RESPONSES = {"counter": "Obstruidas", "scatter": "Dispersadas", "silence": "Silenciadas", "ignored": "Ignoradas"}
THREATS = {"investigation": "Investigación", "raid": "Redada", "occult": "Amenaza oculta"}
REASONS = {
    "awakened": "Victoria",
    "world_awareness": "Awareness",
    "deadline": "Plazo",
    "conceded": "Cierre voluntario",
    "explicit_abandon": "Abandono explícito",
    "replaced_by_new_run": "Reemplazada por otra partida",
}


def validate_batch(value, extra_responses=()):
    awakening.validate_batch(value)
    for event in value["events"]:
        kind, data, month = event["type"], event["data"], event["game_month"]
        if kind in ("threat_spawned", "threat_resolved", "month_snapshot") and event["phase"] not in (
            "playing",
            "alignment",
            "awakening",
        ):
            raise ContractViolation("observation_outside_play")
        if kind == "threat_spawned" and data["due_month"] <= month:
            raise ContractViolation("threat_not_in_future")
        if kind == "threat_resolved":
            if data["response"] != "ignored":
                if data["response"] not in data["legal_responses"] and data["response"] not in extra_responses:
                    raise ContractViolation("response_not_legal")
                if any(data["losses"].values()):
                    raise ContractViolation("answered_threat_cannot_hit")
            elif data["due_month"] > month:
                raise ContractViolation("ignored_before_due")
        if kind == "month_snapshot" and (
            month == 0
            or month % 12
            or data["ready_sites"] > data["funded_sites"]
            or data["funded_sites"] > data["cells"]
        ):
            raise ContractViolation("invalid_annual_snapshot")
        if kind == "speed_changed" and data["previous"] == data["new"]:
            raise ContractViolation("unchanged_speed")


class StreamValidator(awakening.StreamValidator):
    def __init__(self, coverage):
        super().__init__(coverage)
        self.annual_months = set()

    def feed(self, items):
        super().feed(items)
        for _, event in items:
            if event["type"] == "month_snapshot":
                if event["game_month"] in self.annual_months:
                    raise ContractViolation("content_conflict", "conflict")
                self.annual_months.add(event["game_month"])


def validate_stream(items, coverage):
    validator = StreamValidator(coverage)
    validator.feed(sorted(items, key=lambda item: item[1]["sequence"]))
    return validator.incomplete()


def threat_rows(spawned, resolved):
    return [
        {
            "kind": kind,
            "label": label,
            "spawned": spawned[kind],
            "resolved": sum(resolved[kind, response] for response in RESPONSES),
            **{response: resolved[kind, response] for response in RESPONSES},
        }
        for kind, label in THREATS.items()
    ]


def curve_points(curve):
    return " ".join(f"{row['game_month']},{100 - row['awareness']:.4f}" for row in curve)


class RunSummary(BaseSummary):
    def __init__(self, coverage):
        super().__init__(coverage)
        self.spawned = Counter()
        self.resolved = Counter()
        self.threat_decisions = []
        self.snapshots = []
        self.speeds = []

    def add(self, session_id, event):
        super().add(session_id, event)
        kind, data = event["type"], event["data"]
        row = {**data, "game_month": event["game_month"], "sequence": event["sequence"]}
        if kind == "threat_spawned":
            self.spawned[data["kind"]] += 1
        if kind == "threat_resolved":
            self.resolved[data["kind"], data["response"]] += 1
            self.threat_decisions.append(row)
        if kind == "month_snapshot":
            self.snapshots.append(row)
        if kind == "speed_changed":
            self.speeds.append(row)

    def result(self):
        result = super().result()
        result.update(
            telemetry_v3=True,
            threats=threat_rows(self.spawned, self.resolved),
            threat_decisions=self.threat_decisions,
            snapshots=self.snapshots,
            awareness_curve=self.snapshots,
            awareness_points=curve_points(self.snapshots),
            speed_changes=self.speeds,
            reason_label=REASONS.get(self.reason, "Sin final confirmado"),
        )
        return result


def summarize_cohort(reports):
    reports = list(reports)
    result = base_cohort(reports)
    spawned, resolved, speeds, reasons = Counter(), Counter(), Counter(), Counter()
    annual = defaultdict(list)
    for report in reports:
        reasons[report["reason"]] += 1
        for row in report["threats"]:
            spawned[row["kind"]] += row["spawned"]
            for response in RESPONSES:
                resolved[row["kind"], response] += row[response]
        for row in report["speed_changes"]:
            speeds[row["previous"], row["new"]] += 1
        for row in report["snapshots"]:
            annual[row["game_month"]].append(row["awareness"])
    curve = [
        {"game_month": month, "awareness": median(values), "samples": len(values)}
        for month, values in sorted(annual.items())
    ]
    result.update(
        telemetry_v3=True,
        threats=threat_rows(spawned, resolved),
        awareness_curve=curve,
        awareness_points=curve_points(curve),
        speed_changes=[
            {"previous": before, "new": after, "count": count} for (before, after), count in sorted(speeds.items())
        ],
        reasons=[
            {"label": REASONS.get(reason, "Sin final confirmado"), "count": count} for reason, count in reasons.items()
        ],
    )
    return result
