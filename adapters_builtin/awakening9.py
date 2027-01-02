"""The first relic, Vale's trail and the race to seal R'lyeh."""

from apps.playtests.adapter_api import ContractViolation

from . import awakening8

SUMMARY_VERSION = "awakening-9:1"
TEMPLATE_LIBRARY = awakening8.TEMPLATE_LIBRARY
ruleset_of = awakening8.ruleset_of
validate_stream = awakening8.validate_stream
StreamValidator = awakening8.StreamValidator


def validate_batch(value):
    awakening8.validate_batch(value)
    for event in value["events"]:
        if event["type"] == "run_finished" and event["data"]["reason"] == "contained" and event["game_month"] < 216:
            raise ContractViolation("containment_too_early")


class RunSummary(awakening8.RunSummary):
    def __init__(self, coverage):
        super().__init__(coverage)
        self.campaign = None
        self.knowledge = self.circles = self.containment = None

    def add(self, session_id, event):
        super().add(session_id, event)
        kind, data = event["type"], event["data"]
        if kind in ("run_started", "capture_started"):
            self.campaign = "legacy" if data["legacy"] else "new"
        if kind in ("month_snapshot", "investigation_changed"):
            self.knowledge = data["knowledge"]
            self.circles = data["circles"]
            self.containment = data["containment"]

    def result(self):
        result = super().result()
        result.update(
            telemetry_v9=True,
            campaign=self.campaign,
            knowledge=self.knowledge,
            circles=self.circles,
            containment=self.containment,
        )
        return result


def summarize_cohort(reports):
    reports = list(reports)
    result = awakening8.summarize_cohort(reports)
    result.update(
        telemetry_v9=True,
        contained=sum(report["reason"] == "contained" for report in reports),
        legacy=sum(report["campaign"] == "legacy" for report in reports),
    )
    return result
