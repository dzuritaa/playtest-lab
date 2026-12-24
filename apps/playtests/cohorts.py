"""Bounded cohort presentation shared by the private panel and authenticated API."""

from django.utils.translation import gettext as _

from .policy import limits
from .reporting import cohort_for
from .summaries import available_runs, observed_summary


def decorate(report, run):
    report.update(
        id=run.pk,
        tester_id=str(run.tester.client_id),
        tester_label=_("Tester %(id)s") % {"id": str(run.tester.client_id)[:8]},
        first_received_at=run.first_received_at,
        expires_at=run.expires_at,
        last_received_at=run.last_received_at,
    )
    return report


def cohort(runs, adapter, *, total=None, checkpoints=None):
    limit = limits()["cohort_limit"]
    # Aggregation is an explicit bounded sample; pagination/exports still span all runs.
    reports = [decorate(observed_summary(run), run) for run in runs[:limit]]
    observations = [report for report in reports if not report.get("summary_unavailable")]
    summary = cohort_for(adapter, observations)
    if checkpoints is not None:
        observed = {row["name"]: row["runs"] for row in summary.get("checkpoints", [])}
        summary["checkpoints"] = [{"name": name, "runs": observed.get(name, 0)} for name in checkpoints]
    total = runs.count() if total is None else total
    unavailable = (
        (len(reports) - len(observations)) if total == len(reports) else total - available_runs(runs, adapter).count()
    )
    summary.update(
        runs=len(reports),
        testers=len({report["tester_id"] for report in reports}),
        observed_runs=len(observations),
        summary_unavailable=unavailable,
        total_runs=total,
        truncated=total > limit,
        aggregation_limit=limit,
    )
    return summary


def standard_aggregate_download(summary):
    """Only explicitly selected aggregate fields may leave the private panel in this file."""
    counts = (
        "runs",
        "testers",
        "observed_runs",
        "summary_unavailable",
        "total_runs",
        "truncated",
        "aggregation_limit",
        "started",
        "finished",
        "unfinished",
        "complete_runs",
        "partial_runs",
        "runs_with_gaps",
    )
    result = {key: summary[key] for key in counts}
    for section, fields in (
        ("outcomes", ("id", "count")),
        ("event_counts", ("name", "count", "runs")),
        ("checkpoints", ("name", "runs")),
        ("transitions", ("name", "observations", "median_ms")),
    ):
        result[section] = [{key: row[key] for key in fields} for row in summary[section]]

    result["metrics"] = []
    for row in summary["metrics"]:
        metric = {key: row[key] for key in ("name", "count", "sum", "min", "max")}
        # Rebuild the CLI's lookup from the same declared options instead of copying an open-ended mapping.
        options = [{"value": item["value"], "count": item["count"]} for item in row["options"]]
        metric["options"] = options
        metric["values"] = {item["value"]: item["count"] for item in options}
        result["metrics"].append(metric)
    return result
