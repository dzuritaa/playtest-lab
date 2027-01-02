"""Executable ping adapter template; copy with contracts/playtests/starter/."""

from playtest_lab.stream import StreamValidator as StreamValidator
from playtest_lab.stream import validate_batch as validate_batch
from playtest_lab.stream import validate_stream as validate_stream

SUMMARY_VERSION = "starter-1:1"


class RunSummary:
    def __init__(self, coverage):
        self.coverage, self.count = coverage, 0

    def add(self, session_id, event):
        self.count += 1

    def result(self):
        return {"events": self.count, "coverage": self.coverage}


def summarize_cohort(reports):
    return {"runs": len(reports), "testers": len({report["tester_id"] for report in reports})}
