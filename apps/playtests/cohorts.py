"""Bounded cohort presentation shared by the private panel and authenticated API."""

from django.utils.translation import gettext as _

from .adapters import descriptor
from .policy import limits
from .reporting import cohort_for
from .summaries import available_runs, observed_summary


def reports_for(runs, adapter, *, stream=False):
    # Each selection belongs to one round. Never fetch its build definition per run.
    rows = runs.values_list(
        "pk",
        "tester__client_id",
        "summary",
        "summary_version",
        "rebuild_failed_at",
        "coverage",
        "first_received_at",
        "expires_at",
        "last_received_at",
        named=True,
    )
    version = descriptor(adapter).summary_version
    label = _("Tester %(id)s")
    for row in rows.iterator(chunk_size=100) if stream else rows:
        yield decorate(observed_summary(row, version=version), row, row.tester__client_id, label)


def run_report(run):
    return decorate(observed_summary(run), run, run.tester.client_id, _("Tester %(id)s"))


def decorate(report, run, tester_id, label):
    tester_id = str(tester_id)
    report.update(
        id=run.pk,
        tester_id=tester_id,
        tester_label=label % {"id": tester_id[:8]},
        first_received_at=run.first_received_at,
        expires_at=run.expires_at,
        last_received_at=run.last_received_at,
    )
    return report


def cohort(runs, adapter, *, total=None, checkpoints=None):
    limit = limits()["cohort_limit"]
    # Aggregation is an explicit bounded sample; pagination/exports still span all runs.
    if adapter == "standard-1":
        # Standard aggregates only count distinct testers. Within a round the FK
        # is unique per client ID, so no tester join, labels or timestamps are needed.
        version = descriptor(adapter).summary_version
        rows = runs[:limit].values_list(
            "tester_id", "summary", "summary_version", "rebuild_failed_at", "coverage", named=True
        )
        reports = []
        for row in rows:
            report = observed_summary(row, version=version)
            report["tester_id"] = row.tester_id
            reports.append(report)
    else:
        reports = list(reports_for(runs[:limit], adapter))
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
