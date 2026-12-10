"""Capstone invocations, observed rite months and cumulative talent yields."""

from collections import Counter, defaultdict
from statistics import median

from apps.playtests.adapter_api import ContractViolation

from . import awakening4

TEMPLATE_LIBRARY = awakening4.TEMPLATE_LIBRARY
ruleset_of = awakening4.ruleset_of

SUMMARY_VERSION = "awakening-5:5"
MAX_TALENTS = 6
BLOCKERS = ("scattered", "unsupported", "dormant", "destroyed", "unprepared")


def observed():
    return {"invocations": set(), "months": set(), "required": None}


def validate_observations(events, seen=None):
    """Local facts only: no catalog, prices, missing months or game simulation.

    ``seen`` carries capstones, rite months and the rite requirement across batches.
    """
    seen = observed() if seen is None else seen
    invocations, months = seen["invocations"], seen["months"]
    for event in events:
        kind, data = event["type"], event["data"]
        if kind == "capstone_invoked":
            if event["phase"] not in ("playing", "alignment", "awakening"):
                raise ContractViolation("capstone_outside_play")
            if data["talent"] in invocations:
                raise ContractViolation("duplicate_capstone")
            if len(invocations) >= MAX_TALENTS:
                raise ContractViolation("too_many_capstones")
            invocations.add(data["talent"])
        if kind in ("awakening_started", "rite_month"):
            if seen["required"] is not None and data["required"] != seen["required"]:
                raise ContractViolation("rite_required_changed")
            seen["required"] = data["required"]
        if kind == "rite_month":
            if event["phase"] != "awakening" or event["game_month"] == 0:
                raise ContractViolation("rite_month_outside_rite")
            if event["game_month"] in months or len(months) >= 24:
                raise ContractViolation("duplicate_or_excess_rite_month")
            months.add(event["game_month"])
            if data["progress"] > data["required"]:
                raise ContractViolation("rite_progress_exceeds_required")
            if len({row["region"] for row in data["blockers"]}) != len(data["blockers"]):
                raise ContractViolation("duplicate_blocked_region")
        if kind == "month_snapshot" and len(data["yields"]) != data["talents"]:
            raise ContractViolation("yield_talent_count_mismatch")


def validate_batch(value):
    awakening4.validate_batch(value, extra_responses=("forgotten",))
    validate_observations(value["events"])


class StreamValidator(awakening4.StreamValidator):
    def __init__(self, coverage):
        super().__init__(coverage)
        self.observed = observed()
        # A complete prefix reveals ownership; partial captures and gaps do not.
        self.known, self.prefix, self.prefix_sequence = set(), coverage == "from_start", 0

    def feed(self, items):
        super().feed(items)
        try:
            validate_observations((event for _, event in items), self.observed)
            for _, event in items:
                if event["sequence"] != self.prefix_sequence + 1 or event["type"] == "capture_gap":
                    self.prefix = False
                self.prefix_sequence = event["sequence"]
                data = event["data"]
                if event["type"] == "talent_taken":
                    if len(self.known | {data["talent"]}) > MAX_TALENTS:
                        raise ContractViolation("too_many_known_talents")
                    self.known.add(data["talent"])
                if event["type"] == "capstone_invoked" and self.prefix and data["talent"] not in self.known:
                    raise ContractViolation("unowned_capstone")
                if event["type"] == "month_snapshot":
                    yields = set(data["yields"])
                    if not self.known.issubset(yields) or (self.prefix and yields != self.known):
                        raise ContractViolation("unowned_or_missing_talent_yield")
                    self.known.update(yields)
        except ValueError:
            raise ContractViolation("content_conflict", "conflict") from None


def validate_stream(items, coverage):
    validator = StreamValidator(coverage)
    validator.feed(sorted(items, key=lambda item: item[1]["sequence"]))
    return validator.incomplete()


def blocker_rows(months):
    # One month may have several blockers. Count a cause once per month.
    reasons = Counter(reason for row in months for reason in {b["reason"] for b in row["blockers"]})
    regions = Counter((b["region"], b["reason"]) for row in months for b in row["blockers"])
    return (
        [{"reason": reason, "months": reasons[reason]} for reason in BLOCKERS],
        [{"region": region, "reason": reason, "months": count} for (region, reason), count in sorted(regions.items())],
    )


class RunSummary(awakening4.RunSummary):
    def __init__(self, coverage):
        super().__init__(coverage)
        self.capstones = []
        self.rite_months = []
        self.rite_required = None
        self.rite_sacrifices = 0
        self.yields = {}

    def add(self, session_id, event):
        super().add(session_id, event)
        kind, data = event["type"], event["data"]
        row = {**data, "game_month": event["game_month"], "sequence": event["sequence"]}
        if kind == "capstone_invoked":
            self.capstones.append(row)
        if kind == "rite_month":
            self.rite_months.append(row)
        if kind in ("awakening_started", "rite_month"):
            self.rite_required = data["required"]
        if kind == "action_performed" and data.get("rite_advanced"):
            self.rite_sacrifices += 1
        if kind == "month_snapshot":
            for talent, value in data["yields"].items():
                self.yields[talent] = {"talent": talent, "value": value, "game_month": event["game_month"]}

    def result(self):
        result = super().result()
        for row in result["threats"]:
            row.pop("offering")
            row["forgotten"] = self.resolved[row["kind"], "forgotten"]
            row["resolved"] += row["forgotten"]
        halted = [row for row in self.rite_months if not row["advancing"]]
        reasons, regions = blocker_rows(halted)
        result.update(
            telemetry_v5=True,
            capstone_invocations=self.capstones,
            rite_months=self.rite_months,
            rite_required=self.rite_required,
            rite_observed_months=len(self.rite_months),
            rite_halted_months=halted,
            rite_halted_count=len(halted),
            rite_blocker_causes=reasons,
            rite_blocker_regions=regions,
            rite_sacrifices_advanced=self.rite_sacrifices,
            talent_yields=[self.yields[key] for key in sorted(self.yields)],
        )
        return result


def summarize_cohort(reports):
    reports = list(reports)
    # The v4 aggregation expects its historical response; v5 replaces it.
    result = awakening4.summarize_cohort(
        [{**report, "threats": [{**row, "offering": 0} for row in report["threats"]]} for report in reports]
    )
    for row in result["threats"]:
        row.pop("offering")
        row["forgotten"] = sum(
            r["forgotten"] for report in reports for r in report["threats"] if r["kind"] == row["kind"]
        )
        row["resolved"] += row["forgotten"]
    capstones = defaultdict(list)
    yields = defaultdict(list)
    halted = []
    for report in reports:
        for row in report["capstone_invocations"]:
            capstones[row["talent"]].append(row["game_month"])
        for row in report["talent_yields"]:
            yields[row["talent"]].append(row["value"])
        halted.extend(report["rite_halted_months"])
    reasons, regions = blocker_rows(halted)
    result.update(
        telemetry_v5=True,
        capstones=[
            {"talent": talent, "count": len(months), "median_month": median(months), "months": sorted(months)}
            for talent, months in sorted(capstones.items())
        ],
        rite_observed_months=sum(report["rite_observed_months"] for report in reports),
        rite_halted_count=len(halted),
        rite_blocker_causes=reasons,
        rite_blocker_regions=regions,
        rite_sacrifices_advanced=sum(report["rite_sacrifices_advanced"] for report in reports),
        talent_yields=[
            {"talent": talent, "samples": len(values), "total": sum(values), "median": median(values)}
            for talent, values in sorted(yields.items())
        ],
    )
    return result
