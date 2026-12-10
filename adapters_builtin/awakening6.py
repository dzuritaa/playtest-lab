"""Observed regional Madness, annual Dread samples and granted threat grace."""

from . import awakening5

TEMPLATE_LIBRARY = awakening5.TEMPLATE_LIBRARY
ruleset_of = awakening5.ruleset_of

SUMMARY_VERSION = "awakening-6:4"

# The v6 schema adds local type/range constraints; v5 stream invariants remain.
validate_batch = awakening5.validate_batch
validate_stream = awakening5.validate_stream
StreamValidator = awakening5.StreamValidator


class RunSummary(awakening5.RunSummary):
    def __init__(self, coverage):
        super().__init__(coverage)
        self.grace_count = self.grace_total = 0
        self.madness_count = self.madness_total = 0
        self.madness_max = self.dread_total = self.quickened_max = None

    def add(self, session_id, event):
        super().add(session_id, event)
        data = event["data"]
        if event["type"] == "threat_resolved" and data["grace_months"] > 0:
            self.grace_count += 1
            self.grace_total += data["grace_months"]
        if event["type"] == "month_snapshot":
            values = list(data["madness"].values())
            self.madness_count += len(values)
            self.madness_total += sum(values)
            if values:
                self.madness_max = max([self.madness_max or 0, *values])
            self.dread_total = (self.dread_total or 0) + data["madness_dread"]
            self.quickened_max = max(self.quickened_max or 0, data["quickened_sites"])

    def result(self):
        result = super().result()
        result.update(
            telemetry_v6=True,
            madness_samples=self.madness_count,
            madness_total=self.madness_total,
            madness_mean=self.madness_total / self.madness_count if self.madness_count else None,
            madness_max=self.madness_max,
            madness_dread_approx=self.dread_total,
            quickened_sites_max=self.quickened_max,
            grace_periods_count=self.grace_count,
            grace_months_total=self.grace_total,
        )
        return result


def summarize_cohort(reports):
    reports = list(reports)
    result = awakening5.summarize_cohort(reports)
    # Weight each received regional value equally, with exact counters over all events.
    count = sum(report["madness_samples"] for report in reports)
    total = sum(report["madness_total"] for report in reports)

    def maximum(key):
        return max((report[key] for report in reports if report[key] is not None), default=None)

    dread = [report["madness_dread_approx"] for report in reports if report["madness_dread_approx"] is not None]
    result.update(
        telemetry_v6=True,
        madness_samples=count,
        madness_total=total,
        madness_mean=total / count if count else None,
        madness_max=maximum("madness_max"),
        madness_dread_approx=sum(dread) if dread else None,
        quickened_sites_max=maximum("quickened_sites_max"),
        grace_periods_count=sum(report["grace_periods_count"] for report in reports),
        grace_months_total=sum(report["grace_months_total"] for report in reports),
    )
    return result
