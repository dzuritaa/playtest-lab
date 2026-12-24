"""Narrative pages observed when they open, on the v7 event envelope."""

from apps.playtests.adapter_api import ContractViolation

from . import awakening7

SUMMARY_VERSION = "awakening-8:1"
TEMPLATE_LIBRARY = awakening7.TEMPLATE_LIBRARY
ruleset_of = awakening7.ruleset_of
validate_stream = awakening7.validate_stream
StreamValidator = awakening7.StreamValidator
RunSummary = awakening7.RunSummary
summarize_cohort = awakening7.summarize_cohort


def validate_batch(value):
    awakening7.validate_batch(value)
    for event in value["events"]:
        if event["type"] == "page_opened" and not set(event["data"]["legal"]) <= set(event["data"]["choices"]):
            raise ContractViolation("legal_choice_not_offered")
