"""Talent choices, spare seals and escape routes observed under alignment-5."""

from collections import Counter, defaultdict

from ..errors import ContractViolation
from . import awakening3
from .history import record

SUMMARY_VERSION = "awakening-4:4"
TEMPLATE_LIBRARY = awakening3.TEMPLATE_LIBRARY
ruleset_of = awakening3.ruleset_of
BRANCHES = ("congregation", "hidden_hand", "harbinger")


def validate_batch(value, extra_responses=("offering",)):
    awakening3.validate_batch(value, extra_responses=extra_responses)
    for event in value["events"]:
        kind, data = event["type"], event["data"]
        if kind == "talent_taken" and event["phase"] not in ("playing", "alignment", "awakening"):
            raise ContractViolation("talent_outside_play")
        if kind == "threat_spawned" and data["cornered"] != (
            not {"counter", "silence"}.intersection(data["legal_responses"])
        ):
            raise ContractViolation("cornered_options_mismatch")
        if kind == "month_snapshot" and data["talents"] + data["unused_slots"] > 6:
            raise ContractViolation("invalid_talent_slots")
    # Check choices inside this body as well as across bodies in validate_stream.
    validate_talents(value["events"])


def validate_talents(events, talents=None, slot=0):
    """Return the last slot; ``talents`` carries the choices already seen."""
    talents = set() if talents is None else talents
    for event in events:
        if event["type"] != "talent_taken":
            continue
        data = event["data"]
        if data["talent"] in talents or data["slot"] <= slot:
            raise ContractViolation("duplicate_or_reversed_talent_slot")
        talents.add(data["talent"])
        slot = data["slot"]
    return slot


class StreamValidator(awakening3.StreamValidator):
    def __init__(self, coverage):
        super().__init__(coverage)
        self.talents, self.slot = set(), 0

    def feed(self, items):
        super().feed(items)
        try:
            self.slot = validate_talents((event for _, event in items), self.talents, self.slot)
        except ValueError:
            raise ContractViolation("content_conflict", "conflict") from None


def validate_stream(items, coverage):
    validator = StreamValidator(coverage)
    validator.feed(sorted(items, key=lambda item: item[1]["sequence"]))
    return validator.incomplete()


def branch_rows(counts):
    total = sum(counts.values())
    return [
        {
            "id": branch,
            "count": counts[branch],
            "percent": round(counts[branch] / total * 100) if total else 0,
        }
        for branch in BRANCHES
    ]


class RunSummary(awakening3.RunSummary):
    def __init__(self, coverage):
        super().__init__(coverage)
        self.talents = []
        self.cornered = []
        self.new_actions: Counter[str] = Counter()

    def add(self, session_id, event):
        super().add(session_id, event)
        kind, data = event["type"], event["data"]
        row = {**data, "game_month": event["game_month"], "sequence": event["sequence"]}
        if kind == "talent_taken":
            self.talents.append(row)
        if kind == "threat_spawned" and data["cornered"]:
            record(self.history_counts, "cornered", self.cornered, row)
        if kind == "action_performed" and data["action"] in ("bury", "restore"):
            self.new_actions[data["action"]] += 1

    def result(self):
        result = super().result()
        result.pop("doctrine")
        for row in result["threats"]:
            row["offering"] = self.resolved[row["kind"], "offering"]
            row["resolved"] += row["offering"]
        result.update(
            telemetry_v4=True,
            talent_choices=self.talents,
            branches=branch_rows(Counter(row["branch"] for row in self.talents)),
            unused_slot_months=[row["game_month"] for row in self.snapshots if row["unused_slots"] > 0],
            cornered_threats=self.cornered,
            cornered_count=self.history_counts["cornered"],
            bury_count=self.new_actions["bury"],
            restore_count=self.new_actions["restore"],
        )
        return result


def summarize_cohort(reports):
    reports = list(reports)
    # The inherited choice distribution requires the old key; never expose it in v4.
    result = awakening3.summarize_cohort([{**report, "doctrine": None} for report in reports])
    result["choices"].pop("doctrine")
    for row in result["threats"]:
        row["offering"] = sum(
            r["offering"] for report in reports for r in report["threats"] if r["kind"] == row["kind"]
        )
        row["resolved"] += row["offering"]
    counts: Counter[str] = Counter()
    branch_runs: Counter[str] = Counter()
    annual: dict[int, dict[str, int]] = defaultdict(lambda: {"samples": 0, "with_unused_slots": 0})
    for report in reports:
        for row in report["branches"]:
            counts[row["id"]] += row["count"]
            branch_runs[row["id"]] += row["count"] > 0
        for row in report["snapshots"]:
            annual[row["game_month"]]["samples"] += 1
            annual[row["game_month"]]["with_unused_slots"] += row["unused_slots"] > 0
    result.update(
        telemetry_v4=True,
        branches=[{**row, "runs": branch_runs[row["id"]]} for row in branch_rows(counts)],
        unused_slot_months=[{"game_month": month, **values} for month, values in sorted(annual.items())],
        cornered_count=sum(report["cornered_count"] for report in reports),
        bury_count=sum(report["bury_count"] for report in reports),
        restore_count=sum(report["restore_count"] for report in reports),
    )
    return result
