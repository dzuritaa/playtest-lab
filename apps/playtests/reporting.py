"""Adapter-selected report dispatch, with no game vocabulary."""

from .adapters import LEGACY_DEFAULT, get_adapter


def summarize_for(adapter, events, coverage):
    summary = get_adapter(adapter).RunSummary(coverage)
    for session_id, event in events:
        summary.add(session_id, event)
    return summary.result()


def cohort_for(adapter, reports):
    return get_adapter(adapter).summarize_cohort(reports)


def summarize_run(events, coverage):
    return summarize_for(LEGACY_DEFAULT, events, coverage)


def summarize_cohort(reports):
    return cohort_for(LEGACY_DEFAULT, reports)
