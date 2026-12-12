"""Deep powers and story choices on the v6 event envelope."""

from . import awakening4, awakening5, awakening6

SUMMARY_VERSION = "awakening-7:1"
validate_stream = awakening6.validate_stream
StreamValidator = awakening6.StreamValidator
TEMPLATE_LIBRARY = awakening6.TEMPLATE_LIBRARY
ruleset_of = awakening6.ruleset_of

POWERS = ("devour", "prophecy")


def validate_batch(value):
    awakening4.validate_batch(value, extra_responses=("forgotten", *POWERS))
    awakening5.validate_observations(value["events"])


class RunSummary(awakening6.RunSummary):
    def result(self):
        result = super().result()
        result["telemetry_v7"] = True
        for row in result["threats"]:
            for power in POWERS:
                row[power] = self.resolved[row["kind"], power]
                row["resolved"] += row[power]
        return result


def summarize_cohort(reports):
    reports = list(reports)
    result = awakening6.summarize_cohort(reports)
    result["telemetry_v7"] = True
    for row in result["threats"]:
        for power in POWERS:
            row[power] = sum(
                r[power] for report in reports for r in report["threats"] if r["kind"] == row["kind"]
            )
            row["resolved"] += row[power]
    return result
