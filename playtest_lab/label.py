"""Versioned declarations and offline checking of the player's own local record.

No Django, network or database access. A hash identifies content, not an author.
"""

from collections import Counter
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
import math
import re
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from apps.playtests.contract import validate_bytes
from apps.playtests.contract_limits import CLOCK_PARTS, LIMITS, ROOT, compact

from .client_config import validate_config
from .definitions import DEFINITION_SCHEMA, closed, require_valid, validate_events
from .records import EXPORT_SCHEMA, group_runs, stream_gaps
from .text import CONTROL, CONTROL_PATTERN, safe_text

ENVELOPE_SCHEMA = json.loads((ROOT / "v1/envelope.schema.json").read_text())
STANDARD_SCHEMA = json.loads((ROOT / "standard-1/batch.schema.json").read_text())
EVENT_TYPES = ["session_started", "run_started", "checkpoint", "custom_event", "run_finished", "capture_gap"]
OUTCOMES = ["completed", "failed", "abandoned"]
REDACTION = ["email", "phone", "url", "uuid"]
NOT_CHECKED = [
    "other_network_channels",
    "server_storage_and_deletion",
    "operator_identity",
    "wall_clock_window",
    "network_metadata",
]
FINDING_CODES = frozenset(
    {
        "label_hash_mismatch",
        "export_bound_to_other_label",
        "export_not_bound",
        "configuration_differs_from_label",
        "envelope_invalid",
        "identifier_mismatch",
        "undeclared_comment",
        "undeclared_checkpoint",
        "undeclared_custom_event",
        "undeclared_property",
        "missing_property",
        "value_not_declared",
        "conflicting_local_event",
        "stream_invalid",
        "capture_gaps",
        "history_omitted",
        "comment_limit_exceeded",
    }
)


def literal(value):
    return {"const": value}


LABEL_SCHEMA = closed(
    {
        "label_format": literal("playtest-lab-data-label"),
        "label_version": literal(1),
        "operator": closed(
            {
                "name": {"type": "string", "minLength": 1, "maxLength": 120},
                "contact": {"type": ["string", "null"], "maxLength": 2048},
            }
        ),
        "game": closed(
            {
                "title": {"type": "string", "minLength": 1, "maxLength": 200},
                "studio": {"type": "string", "minLength": 1, "maxLength": 200},
            }
        ),
        "destination": closed(
            {"server_url": {"type": "string", "maxLength": 2048}, "upload_path": literal("/api/playtests/v1/batches/")}
        ),
        "round": closed(
            {
                **{name: {"type": "string", "maxLength": 36} for name in ("round_id", "build_id", "collection_id")},
                "closes_at": {"type": "string", "maxLength": 64},
                "late_upload_days": literal(LIMITS["late_upload_days"]),
                "synthetic": {"type": "boolean"},
            }
        ),
        "records": closed(
            {
                "envelope": literal("urn:playtest-lab:envelope:1.0"),
                "adapter": literal("standard-1"),
                "participation_version": literal("playtests-v1"),
                "random_identifiers": literal(["tester_id", "run_id", "session_id", "batch_id", "event_id"]),
                "clock_fields": literal(["elapsed_ms", *CLOCK_PARTS]),
                "event_types": literal(EVENT_TYPES),
                "run_outcomes": literal(OUTCOMES),
                "run_coverage": literal(["from_start", "partial"]),
                "session_modes": literal(["new", "resume", "partial"]),
                "event_fields": literal(["event_id", "sequence", "clock"]),
                "capture_gap": literal(ENVELOPE_SCHEMA["$defs"]["capture_gap"]["then"]["properties"]["data"]),
                "definition": deepcopy(DEFINITION_SCHEMA),
            }
        ),
        "comments": closed(
            {
                "stored": {"type": "boolean"},
                "max_characters": {"type": "integer", "minimum": 1, "maximum": LIMITS["max_comment_characters"]},
                "max_per_run": {"type": "integer", "minimum": 1, "maximum": LIMITS["max_comments_per_run"]},
                "redaction": literal(REDACTION),
            }
        ),
        "server_adds": literal(["receipt_time", "expiry_time", "derived_run_summary"]),
        "retention": closed(
            {
                "detailed_records_months": literal(LIMITS["retention_calendar_months"]),
                "counted_from": literal("first_receipt"),
                "purge": literal("scheduled"),
                "kept_after_purge": literal(["design_decisions"]),
                "backups": literal("operator_managed"),
            }
        ),
        "access": closed({"readers": literal("operator_and_assigned_project_members"), "run_export": literal(True)}),
        "erasure": closed(
            {
                "request_to": literal("operator"),
                "player_provides": literal("tester_id_from_local_export"),
                "effect": literal("delete_round_records_and_block_further_uploads"),
            }
        ),
    }
)


# Constrain every string leaf, including URLs, dates and nested build definitions.
def constrain_text(schema, seen):
    if id(schema) in seen:
        return
    seen.add(id(schema))
    if isinstance(schema, dict):
        for key, child in list(schema.items()):
            if key != "const":
                constrain_text(child, seen)
        if schema.get("type") == "string" or isinstance(schema.get("type"), list) and "string" in schema["type"]:
            schema.setdefault("allOf", []).append({"not": {"type": "string", "pattern": CONTROL_PATTERN}})
    elif isinstance(schema, list):
        for child in schema:
            constrain_text(child, seen)


constrain_text(LABEL_SCHEMA, set())
LABEL_VALIDATOR = Draft202012Validator(LABEL_SCHEMA)


def validate_contact(value):
    if value is None:
        return value
    if not isinstance(value, str) or len(value) > 2048 or (CONTROL.search(value) or any(c.isspace() for c in value)):
        raise ValueError("operator_contact_requires_https_or_mailto")
    url = urlsplit(value)
    if url.scheme == "https" and url.hostname and not url.username and not url.password:
        url.port
        return value
    if url.scheme == "mailto" and url.path and "@" in url.path and not url.netloc:
        return value
    raise ValueError("operator_contact_requires_https_or_mailto")


def label_configuration(label):
    return {
        "format_version": 1,
        "server_url": label["destination"]["server_url"],
        "adapter": label["records"]["adapter"],
        **{key: label["round"][key] for key in ("round_id", "build_id", "collection_id", "closes_at")},
        "is_test": label["round"]["synthetic"],
        "definition": label["records"]["definition"],
    }


def validate_label(label):
    require_valid(LABEL_VALIDATOR, label, "label_invalid")
    validate_config(label_configuration(label))
    validate_contact(label["operator"]["contact"])
    canonical_bytes(label)  # Also reject non-finite numbers and invalid Unicode.
    return label


def canonical_bytes(value):
    """JCS on the label domain: ASCII keys, Unicode strings, numbers |x| <= 1e9.

    Python's shortest round-trip digits use ECMAScript's notation after adjusting
    the 1e-6 decimal threshold and exponent zero padding. No Unicode normalization.
    """

    def encode(item):
        if isinstance(item, dict):
            if any(not isinstance(key, str) or not key.isascii() for key in item):
                raise ValueError("canonical_keys_require_ascii")
            return "{" + ",".join(json.dumps(key) + ":" + encode(item[key]) for key in sorted(item)) + "}"
        if isinstance(item, list):
            return "[" + ",".join(encode(child) for child in item) + "]"
        if type(item) in (int, float):
            if not math.isfinite(item) or abs(item) > 1e9:
                raise ValueError("canonical_number_out_of_range")
            if item == int(item):
                return str(int(item))
            digits = repr(item)
            if abs(item) >= 1e-6:
                return format(Decimal(digits), "f")
            mantissa, exponent = digits.split("e")
            return mantissa + "e" + str(int(exponent))
        return json.dumps(item, ensure_ascii=False, allow_nan=False)

    return encode(value).encode("utf-8")


def label_sha256(label):
    return hashlib.sha256(canonical_bytes(label)).hexdigest()


def short_hash(value):
    return " ".join(value[index : index + 4] for index in range(0, 16, 4))


def build_label(config, *, operator_name, operator_contact, game_title, studio_name, comments_stored, comment_limits):
    validate_config(config)
    label = {
        "label_format": "playtest-lab-data-label",
        "label_version": 1,
        "operator": {"name": operator_name, "contact": operator_contact},
        "game": {"title": game_title, "studio": studio_name},
        "destination": {"server_url": config["server_url"], "upload_path": "/api/playtests/v1/batches/"},
        "round": {
            **{key: config[key] for key in ("round_id", "build_id", "collection_id", "closes_at")},
            "late_upload_days": LIMITS["late_upload_days"],
            "synthetic": config["is_test"],
        },
        "records": {
            "envelope": "urn:playtest-lab:envelope:1.0",
            "adapter": "standard-1",
            "participation_version": "playtests-v1",
            "random_identifiers": ["tester_id", "run_id", "session_id", "batch_id", "event_id"],
            "clock_fields": ["elapsed_ms", *CLOCK_PARTS],
            "event_types": EVENT_TYPES.copy(),
            "run_outcomes": OUTCOMES.copy(),
            "run_coverage": ["from_start", "partial"],
            "session_modes": ["new", "resume", "partial"],
            "event_fields": ["event_id", "sequence", "clock"],
            "capture_gap": deepcopy(ENVELOPE_SCHEMA["$defs"]["capture_gap"]["then"]["properties"]["data"]),
            "definition": deepcopy(config["definition"]),
        },
        "comments": {
            "stored": comments_stored,
            "max_characters": comment_limits["max_comment_characters"],
            "max_per_run": comment_limits["max_comments_per_run"],
            "redaction": REDACTION.copy(),
        },
        "server_adds": ["receipt_time", "expiry_time", "derived_run_summary"],
        "retention": {
            "detailed_records_months": LIMITS["retention_calendar_months"],
            "counted_from": "first_receipt",
            "purge": "scheduled",
            "kept_after_purge": ["design_decisions"],
            "backups": "operator_managed",
        },
        "access": {"readers": "operator_and_assigned_project_members", "run_export": True},
        "erasure": {
            "request_to": "operator",
            "player_provides": "tester_id_from_local_export",
            "effect": "delete_round_records_and_block_further_uploads",
        },
    }
    return validate_label(label)


def event_finding(definition, event):
    """Name a rejection already decided by the shared definition validator."""
    if event["type"] == "checkpoint":
        return "undeclared_checkpoint", event["data"]["name"]
    declared = next((item for item in definition["events"] if item["name"] == event["data"]["name"]), None)
    if declared is None:
        return "undeclared_custom_event", event["data"]["name"]
    names = {field["name"] for field in declared["fields"]}
    actual = set(event["data"]["properties"])
    if actual - names:
        return "undeclared_property", sorted(actual - names)[0]
    if names - actual:
        return "missing_property", sorted(names - actual)[0]
    return "value_not_declared", event["data"]["name"]


def verify_export(label, export, expect=None):
    validate_label(label)
    fingerprint = label_sha256(label)
    if expect is not None:
        expect = re.sub(r"\s+", "", expect).lower()
    if expect is not None and not re.fullmatch(r"(?:[0-9a-f]{16}|[0-9a-f]{64})", expect):
        raise ValueError("expected_hash_requires_16_or_64_hex")
    require_valid(Draft202012Validator(EXPORT_SCHEMA), export, "export_invalid")
    config = validate_config(export["configuration"])
    findings = []

    def finding(code, severity="fail", **location):
        if code not in FINDING_CODES:
            raise ValueError("unknown_finding_code")
        findings.append({"code": code, "severity": severity, **location})

    expected_hash = "not_given" if expect is None else "mismatch"
    if expect is not None:
        if fingerprint.startswith(expect):
            expected_hash = "matched" if len(expect) == 64 else "prefix_matched"
        else:
            finding("label_hash_mismatch")
    bound = config.get("label_sha256")
    if bound is None:
        finding("export_not_bound", "warning")
    elif bound != fingerprint:
        finding("export_bound_to_other_label")
    for key, value in label_configuration(label).items():
        if config[key] != value:
            finding("configuration_differs_from_label", field=key)
    checked = {
        "batches": len(export["batches"]),
        "events": 0,
        "comments": 0,
        "history_omitted": export["history_omitted"],
    }
    declared_use: Counter[str] = Counter()
    batches = []
    comments: Counter[tuple[str, str]] = Counter()
    comment_batches = set()
    for index, value in enumerate(export["batches"], 1):
        try:
            batch = validate_bytes(compact(value))
        except ValueError as exc:
            # The contract reports schema paths/codes, never submitted values.
            schema_error = re.fullmatch(r"schema_invalid at ([a-zA-Z0-9_/]+) \([a-zA-Z]+\)", str(exc))
            detail = {"field": schema_error[1], "name": "schema_invalid"} if schema_error else {}
            if hasattr(exc, "code"):
                detail = {"name": exc.code}
            finding("envelope_invalid", batch=index, **detail)
            continue
        if any(
            batch[key] != label_configuration(label)[key]
            for key in ("adapter", "collection_id", "round_id", "build_id")
        ):
            finding("identifier_mismatch", batch=index)
        if "comment" in batch:
            checked["comments"] += 1
            if not label["comments"]["stored"]:
                finding("undeclared_comment", batch=index)
            key = (batch["tester_id"], batch["run_id"])
            receipt_key = (*key, batch["comment"]["comment_id"])
            if receipt_key not in comment_batches:
                comments[key] += 1
                comment_batches.add(receipt_key)
            if (
                len(batch["comment"]["text"]) > label["comments"]["max_characters"]
                or comments[key] > label["comments"]["max_per_run"]
            ):
                finding("comment_limit_exceeded", batch=index)
        # Only standard-1 batches are suitable for the standard stream validator.
        if batch["adapter"] != "standard-1":
            continue
        batches.append(batch)
        for event in batch["events"]:
            checked["events"] += 1
            try:
                validate_events(label["records"]["definition"], [event])
            except ValueError:
                code, name = event_finding(label["records"]["definition"], event)
                finding(code, batch=index, sequence=event["sequence"], name=name)
            else:
                kind = event["type"]
                key_name = kind + ":" + event["data"]["name"] if kind in ("checkpoint", "custom_event") else kind
                declared_use[key_name] += 1
    complete = False
    try:
        runs = group_runs(batches)
    except ValueError as exc:
        finding("conflicting_local_event" if str(exc) == "conflicting_local_event" else "stream_invalid")
    else:
        try:
            if stream_gaps(runs):
                finding("capture_gaps", "info")
            else:
                complete = (
                    bool(checked["events"]) and len(batches) == checked["batches"] and not export["history_omitted"]
                )
        except ValueError:
            finding("stream_invalid")
    not_checked = NOT_CHECKED.copy()
    if export["history_omitted"]:
        finding("history_omitted", "info")
        not_checked.append("omitted_history")
    ok = not any(item["severity"] == "fail" for item in findings)
    return {
        "ok": ok,
        "command": "verify-export",
        "verdict": "pass" if ok else "fail",
        "label_sha256": fingerprint,
        "expected_hash": expected_hash,
        "export_bound": None if bound is None else bound == fingerprint,
        "complete_record": complete,
        "checked": checked,
        "declared_use": dict(sorted(declared_use.items())),
        "findings": findings,
        "not_checked": not_checked,
        "uploaded": False,
    }


def render_verification(report, label=None):
    checked = report["checked"]
    lines = [
        f"Data label {short_hash(report['label_sha256'])}",
        f"Export: {checked['batches']} batches, {checked['events']} events, {checked['comments']} comments, {checked['history_omitted']} omitted from local history",
        "",
    ]
    if label is not None:
        qualifier = "synthetic round" if label["round"]["synthetic"] else "round"
        lines[0] += f"  ({label['game']['title']} · {label['game']['studio']} · {qualifier})"
        lines.insert(
            1,
            f"Operator: {label['operator']['name']} · {label['operator']['contact'] or 'contact not published'}",
        )
    if not report["ok"]:
        headline = "FAIL  This export does not match the label."
    else:
        limits = []
        if report["export_bound"] is None:
            limits.append("no label hash in this export")
        if not checked["events"]:
            limits.append("no events to check")
        elif not report["complete_record"]:
            limits.append("partial record")
        headline = "PASS  Everything recorded in this export is declared on the label."
        if limits:
            headline = "LIMITED PASS  " + ", ".join(limits) + ". Only the supplied data was checked."
    lines.insert(0, headline)
    binding = {True: "yes", False: "no", None: "unknown (missing hash)"}
    lines.append(
        f"Export bound to this label: {binding[report['export_bound']]}. Expected hash: {report['expected_hash']}"
    )
    lines.append("Complete local record: " + ("yes" if report["complete_record"] else "not established"))
    if report["ok"]:
        lines.append("Server, round, build, collection, close, synthetic flag and definition match the label.")
        if report["declared_use"]:
            lines.append(
                "Declared use: " + ", ".join(f"{name}: {count}" for name, count in report["declared_use"].items())
            )
    for item in report["findings"]:
        location = ", ".join(f"{key} {item[key]}" for key in ("batch", "sequence", "field", "name") if key in item)
        lines.append(f"  {item['severity']}: {item['code']}" + (f" ({location})" if location else ""))
    lines.extend(
        [
            "",
            "Not checked by this tool: other code in the game; what the server stored or deleted; who the operator is; when events happened; network metadata.",
            "This check is for your own editable record, not certification. A 16-hex prefix is for recognition, not adversarial integrity.",
        ]
    )
    return "\n".join(safe_text(line) for line in lines)


def render_markdown(label):
    validate_label(label)
    records, comments = label["records"], label["comments"]
    fingerprint = label_sha256(label)
    lines = [
        f"# Data label · {label['game']['title']} · {label['game']['studio']}",
        "",
        "## Who runs this playtest",
        label["operator"]["name"],
        label["operator"]["contact"] or "The operator has not published a contact.",
        "Declared by the operator; not verified by Playtest Lab.",
        "",
        "## What this build can record",
        "Event types: " + ", ".join(records["event_types"]),
        "Random identifiers: " + ", ".join(records["random_identifiers"]),
        "Relative clocks: " + ", ".join(records["clock_fields"]),
        "Run coverage: " + ", ".join(records["run_coverage"]),
        "Session modes: " + ", ".join(records["session_modes"]),
        "Event fields: " + ", ".join(records["event_fields"]),
        "Capture gap: " + json.dumps(records["capture_gap"], sort_keys=True),
        "Run outcomes: " + ", ".join(records["run_outcomes"]),
        "Checkpoints: " + ", ".join(records["definition"]["checkpoints"]),
        "",
        "| Custom event | Property | Type | Allowed values |",
        "| --- | --- | --- | --- |",
    ]
    for event in records["definition"]["events"]:
        for field in event["fields"] or [{"name": "—", "type": "none"}]:
            allowed = (
                ", ".join(field["choices"])
                if "choices" in field
                else f"{canonical_bytes(field['min']).decode()} to {canonical_bytes(field['max']).decode()}"
                if "min" in field
                else "true, false"
                if field["type"] == "boolean"
                else "no properties"
            )
            lines.append(f"| {event['name']} | {field['name']} | {field['type']} | {allowed} |")
    lines.extend(
        [
            "",
            "## What the format has no field for",
            "Name, email, account, device ID, location, free-text properties. Declared properties can still describe a person; judging them is up to you.",
            "",
            "## Comments",
            f"Stored: {comments['stored']}. Maximum {comments['max_characters']} characters, {comments['max_per_run']} per run. Redaction: {', '.join(comments['redaction'])}.",
            "Redaction cannot remove every identifying sentence.",
            "",
            "## Where it goes and who can read it",
            f"Data is sent to {label['destination']['server_url']}; upload path {label['destination']['upload_path']}. Operator and assigned project members can read records and export runs.",
            f"Round {label['round']['round_id']}; build {label['round']['build_id']}; collection {label['round']['collection_id']}. Closes {label['round']['closes_at']}; late uploads {label['round']['late_upload_days']} days. Synthetic: {label['round']['synthetic']}.",
            "",
            "## How long it is kept",
            f"Detailed records: {label['retention']['detailed_records_months']} calendar months from first receipt, then scheduled purge. Design decisions remain. Backups are operator-managed. The server adds receipt time, expiry time and a derived run summary.",
            "",
            "## How to ask for deletion",
            "Stopping sharing does not erase uploads. Save your tester_id from the game or your export before clearing local records.",
            "Send only that ID privately to the operator and ask for deletion. Keep the full export on your device."
            if label["operator"]["contact"]
            else "Ask the organizer for a private way to reach the operator before sharing any ID.",
            "",
            "## What this label cannot tell you",
            "- This label covers data sent through Playtest Lab. It does not cover other code in the game.",
            "- Retention is enforced by scheduled purge in the published code; the label cannot show that this operator runs it or what backups hold. The reference server rejects undeclared data and discards comments when disabled only if it runs unmodified code.",
            "- Operator identity is self-declared. A hash identifies content, not its author; fetch the label over HTTPS. This is not a legal compliance statement.",
            "- Your editable local record can omit history (1,024 observations, seven days). The verifier reports omissions; a PASS covers only the files checked. This check is for your own record. Relative clocks cannot establish wall-clock timing.",
            "- IP address and User-Agent reach the host. The reference app does not store them and Nginx suppresses access logs on playtest routes; this cannot be checked from your export.",
            "",
            "## Check your record",
            "Keep the 16-character code the game showed before consent; use it as CODE_SHOWN_IN_GAME below.",
            "Get the verifier: https://github.com/dzuritaa/playtest-lab/blob/main/docs/standard-telemetry.md#developer-cli — download the CLI or clone the repository for the uv command.",
            "Export your record from the game’s playtest menu; download label.json from the label page.",
            '`playtest verify-export export.json --label label.json --expect-sha256 "CODE_SHOWN_IN_GAME"`',
            '`uv run --script contracts/playtests/verify_export.py --label label.json export.json --expect-sha256 "CODE_SHOWN_IN_GAME"`',
            "",
            "## Label fingerprint",
            fingerprint,
            short_hash(fingerprint),
            "The short form is for recognition; the verifier compares the full hash embedded in the export.",
        ]
    )
    return "\n".join(lines) + "\n"
