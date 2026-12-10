"""Observed regional Madness, annual Dread samples and granted threat grace."""

from . import awakening5

SUMMARY_VERSION = "awakening-6:2"

# The v6 schema adds local type/range constraints; v5 stream invariants remain.
validate_batch = awakening5.validate_batch
validate_stream = awakening5.validate_stream
StreamValidator = awakening5.StreamValidator


def madness_metrics(snapshots, decisions):
    snapshots = list(snapshots)
    values = [value for row in snapshots for value in row["madness"].values()]
    grace = [row["grace_months"] for row in decisions if row["grace_months"] > 0]
    return {
        "telemetry_v6": True,
        "madness_samples": len(values),
        "madness_mean": sum(values) / len(values) if values else None,
        "madness_max": max(values, default=None),
        "madness_dread_approx": sum(row["madness_dread"] for row in snapshots) if snapshots else None,
        "quickened_sites_max": max((row["quickened_sites"] for row in snapshots), default=None),
        "grace_periods_count": len(grace),
        "grace_months_total": sum(grace),
    }


class RunSummary(awakening5.RunSummary):
    def result(self):
        result = super().result()
        result.update(madness_metrics(self.snapshots, self.threat_decisions))
        return result


def summarize_cohort(reports):
    reports = list(reports)
    result = awakening5.summarize_cohort(reports)
    # Weight each received regional value equally, rather than each run mean.
    result.update(
        madness_metrics(
            (row for report in reports for row in report["snapshots"]),
            (row for report in reports for row in report["threat_decisions"]),
        )
    )
    return result
