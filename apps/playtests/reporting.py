"""Adapter-selected reports; the original Awakening API remains compatible."""
from .adapters.awakening_reporting import *  # noqa: F401,F403
from .adapters import get_adapter


def summarize_for(adapter, events, coverage):
    summary = get_adapter(adapter).RunSummary(coverage)
    for session_id, event in events:
        summary.add(session_id, event)
    return summary.result()


def cohort_for(adapter, reports):
    return get_adapter(adapter).summarize_cohort(reports)
