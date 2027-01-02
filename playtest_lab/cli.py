"""Developer CLI. Also packaged as a standalone executable with its runtime."""

import argparse
import json
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
import uuid

from jsonschema import Draft202012Validator

from .client_config import validate_config, validate_configured_batch
from .contract import reject_constant, unique_keys, validate_bytes
from .contract_limits import compact
from .definitions import require_valid
from .label import label_sha256, render_markdown, render_verification, validate_label, verify_export
from .manifest import MANIFEST_SCHEMA, ManifestError, new_manifest, validate_manifest
from .records import EXPORT_SCHEMA, group_runs, stream_gaps
from .remote_client import NoRedirect
from .remote_client import request as remote_request
from .text import safe_text

MAX_FILE_BYTES = 8 * 1024 * 1024


def read_file(path, maximum=MAX_FILE_BYTES):
    if str(path) == "-":
        raw = sys.stdin.buffer.read(maximum + 1)
    else:
        with Path(path).open("rb") as stream:
            raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError(f"file_too_large: maximum {maximum} bytes")
    return raw


def config_file(path):
    return validate_config(
        json.loads(read_file(path, 65536), object_pairs_hook=unique_keys, parse_constant=reject_constant)
    )


def label_notice(config):
    status = config.get("label_status")
    if not status:
        return {}
    notice = {"label_status": status}
    if status == "draft":
        notice["warning"] = "DRAFT: the data label can change. Export the FINAL configuration after opening the round."
    return notice


def validate_record(raw, config_path):
    document = json.loads(raw, object_pairs_hook=unique_keys, parse_constant=reject_constant)
    if isinstance(document, dict) and "manifest_version" in document:
        validate_manifest(document)
        return {"ok": True, "command": "validate", "kind": "manifest", "uploaded": False}
    exported = isinstance(document, dict) and "batches" in document
    if exported:
        require_valid(
            Draft202012Validator(EXPORT_SCHEMA),
            document,
            "export_invalid",
        )
        config = validate_config(document["configuration"])
        if config_path and config_file(config_path) != config:
            raise ValueError("export_does_not_match_configuration")
        batches = document["batches"]
    else:
        config = config_file(config_path or "playtest.json")
        batches = [document]
    checked = []
    for value in batches:
        batch = validate_bytes(compact(value))
        validate_configured_batch(config, batch)
        checked.append(batch)
    runs = group_runs(checked)
    gaps = stream_gaps(runs)
    return {
        "ok": True,
        "command": "validate",
        "events": sum(len(events) for events in runs.values()),
        "batches": len(batches),
        "runs_with_gaps": gaps,
        "history_omitted": document["history_omitted"] if exported else 0,
        "uploaded": False,
    }


class _DoctorUnavailable(Exception):
    pass


def _fetch_json(url, maximum):
    request = Request(url, headers={"Accept": "application/json"})
    with build_opener(NoRedirect()).open(request, timeout=5) as response:
        raw = response.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("unexpected_readiness_response")
    try:
        return json.loads(raw, object_pairs_hook=unique_keys, parse_constant=reject_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("unexpected_readiness_response") from exc


def _run_doctor(config):
    base = config["server_url"].rstrip("/")
    try:
        health = _fetch_json(base + "/readyz/", 16384)
    except HTTPError as exc:
        code = exc.code
        if exc.fp is not None:
            exc.close()
        if code not in (403, 404):
            raise
        # Hardened proxies (such as deploy/nginx.conf) restrict /readyz/ to loopback/monitoring.
        # Fall back to the round's public data label without claiming readiness was verified.
        try:
            label = validate_label(_fetch_json(f"{base}/playtests/labels/{config['round_id']}/label.json", 65536))
        except HTTPError as label_exc:
            if label_exc.fp is not None:
                label_exc.close()
            if code == 403:
                raise _DoctorUnavailable(
                    "readiness_restricted: /readyz/ is restricted and the round's data label was unavailable; "
                    "check the round in the panel or run playtest status"
                ) from None
            raise
        except ValueError as err:
            raise ValueError("unexpected_readiness_response") from err
        round_info = label["round"]
        if any(round_info.get(key) != config[key] for key in ("round_id", "build_id", "collection_id")):
            raise ValueError("unexpected_readiness_response")
        return {
            "ok": True,
            "command": "doctor",
            **label_notice(config),
            "scope": "configuration_and_public_label",
            "readiness": "restricted",
            "message": (
                "Configuration valid; server reached via the public data label (/readyz/ is restricted). "
                "Check readiness, collection state and first receipt in the panel or with playtest status."
            ),
        }
    if not isinstance(health, dict) or health.get("status") != "ok":
        raise ValueError("unexpected_readiness_response")
    return {
        "ok": True,
        "command": "doctor",
        **label_notice(config),
        "scope": "configuration_and_public_readiness",
        "message": "Configuration valid; server ready. Check round permissions, pause state and first receipt in the panel.",
    }


def _format_human(command, result):
    if "message" in result:
        return result["message"]
    if command == "init":
        verb = "Dry run: would write" if result.get("dry_run") else "Wrote"
        return f"{verb} {safe_text(result['output'])}"
    if command == "validate":
        if result.get("kind") == "manifest":
            return "Valid manifest (nothing uploaded)."
        events = result.get("events", 0)
        batches = result.get("batches", 0)
        event_word = "event" if events == 1 else "events"
        batch_word = "batch" if batches == 1 else "batches"
        notes = []
        if result.get("runs_with_gaps"):
            gaps = result["runs_with_gaps"]
            notes.append(f"{gaps} {'run' if gaps == 1 else 'runs'} with gaps")
        if result.get("history_omitted"):
            notes.append(f"{result['history_omitted']} history omitted")
        suffix = f"; {', '.join(notes)}" if notes else ""
        return f"Valid: {events} {event_word} in {batches} {batch_word}{suffix} (nothing uploaded)."
    if command == "apply":
        prefix = "Dry run: " if result.get("dry_run") else "Applied: "
        build = result.get("build") or {}
        round_info = result.get("round") or {}
        return (
            f"{prefix}build {safe_text(build.get('id', ''))} ({safe_text(build.get('action', ''))}), "
            f"round {safe_text(round_info.get('id', ''))} ({safe_text(round_info.get('action', ''))})."
        )
    if command == "round":
        state = "paused" if result.get("paused") else safe_text(result.get("status", "updated"))
        return f"Round {safe_text(result.get('round_id', ''))}: {state}."
    if command == "status":
        kind = "test" if result.get("is_test") else "human"
        state = "paused" if result.get("paused") else safe_text(result.get("status", "unknown"))
        collecting = "accepting uploads" if result.get("accepts_collection") else "not accepting uploads"
        if result.get("collection_error"):
            collecting += f" ({safe_text(result['collection_error'])})"
        runs = result.get("runs", 0)
        run_word = "run" if runs == 1 else "runs"
        latest = result.get("latest_received_at")
        tail = f"; latest {safe_text(latest)}" if latest else ""
        return (
            f"Round {safe_text(result.get('round_id', ''))} ({kind}): {state}, {collecting}; {runs} {run_word}{tail}."
        )
    if command == "report":
        kind = "test" if result.get("is_test") else "human"
        summary = result.get("summary") or {}
        observed = summary.get("observed_runs", summary.get("total_runs", 0))
        complete = summary.get("complete_runs", 0)
        partial = summary.get("partial_runs", 0)
        gaps = summary.get("runs_with_gaps", 0)
        lines = [
            f"Report for round {safe_text(result.get('round_id', ''))} ({kind}): "
            f"{observed} observed ({complete} complete, {partial} partial, {gaps} with gaps)."
        ]
        checkpoints = summary.get("checkpoints") or []
        if checkpoints:
            cp_text = ", ".join(f"{safe_text(cp.get('name', ''))}={cp.get('runs', 0)}" for cp in checkpoints[:10])
            lines.append(f"Checkpoints: {cp_text}")
        if summary.get("truncated"):
            lines.append("Note: aggregate report is bounded/truncated; use --json for full disclosures.")
        return "\n".join(lines)
    if command == "config":
        return f"Exported configuration to {safe_text(result['output'])}."
    return json.dumps(result)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="playtest",
        description="Configure and diagnose a Unity, Godot, or standard playtest without a Python or Django project.",
    )
    parser.add_argument("--json", action="store_true", help="Machine-readable results; diagnostics go to stderr.")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Copy exported public settings into a local project; never overwrite files.")
    origin = init.add_mutually_exclusive_group(required=True)
    origin.add_argument("--from", dest="source", help="Configuration JSON downloaded from the panel.")
    origin.add_argument(
        "--manifest", action="store_true", help="Create a new editable manifest locally; makes no network request."
    )
    init.add_argument("--server-url")
    init.add_argument("--project-id")
    init.add_argument("--output")
    init.add_argument("--dry-run", action="store_true")
    validate = sub.add_parser(
        "validate", help="Validate a batch locally against the exact build definition. Nothing is uploaded."
    )
    validate.add_argument("batch", help="JSON batch or local game export, or - for stdin.")
    validate.add_argument(
        "--config",
        help="Public settings JSON; defaults to playtest.json for a batch, or settings embedded in a local export.",
    )
    doctor = sub.add_parser(
        "doctor",
        help="Check configuration and server reachability (/readyz/, or the public data label when restricted); no telemetry is uploaded.",
    )
    doctor.add_argument("--config", default="playtest.json")
    label = sub.add_parser("label", help="Validate and render a data label offline.")
    label.add_argument("file")
    label.add_argument("--markdown", action="store_true", help="Render the full label as Markdown.")
    verify = sub.add_parser("verify-export", help="Check your own local export against a data label; no network.")
    verify.add_argument("export")
    verify.add_argument("--label", required=True)
    verify.add_argument("--expect-sha256", help="64 lowercase hex characters, or a 16-character recognition prefix.")
    for command in (init, validate, doctor, label, verify):
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    schema = sub.add_parser("schema", help="Print the versioned manifest JSON Schema for developers and agents.")
    apply = sub.add_parser("apply", help="Create a build and paused round from a manifest; retries reuse stable IDs.")
    apply.add_argument("manifest")
    apply.add_argument("--dry-run", action="store_true")
    round_parser = sub.add_parser("round", help="Explicit collection controls.")
    round_sub = round_parser.add_subparsers(dest="action", required=True)
    controls = []
    for action in ("open", "pause"):
        control = round_sub.add_parser(action)
        control.add_argument("round_id", nargs="?", help="Round UUID; defaults to round.id in --manifest.")
        controls.append(control)
    status = sub.add_parser("status", help="Inspect authenticated round status and first received run.")
    status.add_argument("round_id", nargs="?", help="Round UUID; defaults to round.id in --manifest.")
    report = sub.add_parser("report", help="Read a bounded aggregate report, with coverage disclosures.")
    report.add_argument("round_id", nargs="?", help="Round UUID; defaults to round.id in --manifest.")
    config = sub.add_parser("config", help="Export public client settings.")
    config_sub = config.add_subparsers(dest="action", required=True)
    export = config_sub.add_parser("export")
    export.add_argument("round_id", nargs="?", help="Round UUID; defaults to round.id in --manifest.")
    export.add_argument("--output", required=True)
    export.add_argument("--force", action="store_true", help="Overwrite an existing output file.")
    for command in (apply, status, report, export, *controls):
        if command is not apply:
            command.add_argument("--manifest", default="playtest.spec.json")
        command.add_argument(
            "--token-file", help="Credential file; alternatively set PLAYTEST_TOKEN_FILE. Never pass a token value."
        )
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    schema.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.command in ("label", "verify-export"):
            label = validate_label(
                json.loads(
                    read_file(args.file if args.command == "label" else args.label, 65536),
                    object_pairs_hook=unique_keys,
                    parse_constant=reject_constant,
                )
            )
            if args.command == "label":
                result = {
                    "ok": True,
                    "command": "label",
                    "label_sha256": label_sha256(label),
                    "markdown": render_markdown(label),
                    "uploaded": False,
                }
            else:
                exported = json.loads(
                    read_file(args.export), object_pairs_hook=unique_keys, parse_constant=reject_constant
                )
                result = verify_export(label, exported, args.expect_sha256)
            print(
                json.dumps(result)
                if args.json
                else result["markdown"]
                if args.command == "label" and args.markdown
                else "Data label " + result["label_sha256"] + "\nUse --markdown for declarations and limits."
                if args.command == "label"
                else render_verification(result, label)
            )
            return 0 if result["ok"] else 1
        if args.command == "schema":
            print(json.dumps(MANIFEST_SCHEMA))
            return 0
        if args.command in ("apply", "round", "status", "report", "config"):
            manifest = validate_manifest(
                json.loads(
                    read_file(args.manifest, 65536), object_pairs_hook=unique_keys, parse_constant=reject_constant
                )
            )
            if args.command == "apply":
                result = remote_request(
                    manifest,
                    "apply/?dry_run=" + ("true" if args.dry_run else "false"),
                    token_file=args.token_file,
                    payload=manifest,
                )
            else:
                raw_round_id = args.round_id or (manifest.get("round") or {}).get("id")
                try:
                    identifier = str(uuid.UUID(str(raw_round_id or "")))
                except ValueError as exc:
                    raise ManifestError("round_id_invalid") from exc
                suffix = (
                    args.action + "/collection/"
                    if args.command == "round"
                    else ("config/" if args.command == "config" else args.command + "/")
                )
                result = remote_request(
                    manifest,
                    f"rounds/{identifier}/" + suffix,
                    token_file=args.token_file,
                    payload={} if args.command == "round" else None,
                )
                if args.command == "config":
                    configuration = validate_config(result.get("configuration"))
                    mode = "w" if args.force else "x"
                    try:
                        with Path(args.output).open(mode, encoding="utf-8") as stream:
                            json.dump(configuration, stream, indent=2, allow_nan=False)
                            stream.write("\n")
                    except FileExistsError:
                        raise ValueError(
                            "output_exists: pass --force or choose another --output; existing files are preserved"
                        ) from None
                    result = {"ok": True, "command": "config", "output": args.output, **label_notice(configuration)}
        elif args.command == "init":
            if args.manifest:
                if not args.server_url or not args.project_id:
                    raise ManifestError("manifest_target_required", message="Set --server-url and --project-id.")
                config = new_manifest(args.server_url, args.project_id)
            else:
                config = config_file(args.source)
            destination = Path(args.output or ("playtest.spec.json" if args.manifest else "playtest.json"))
            if destination.exists():
                raise ValueError("output_exists: choose another --output; existing files are preserved")
            if not args.dry_run:
                with destination.open("x", encoding="utf-8") as stream:
                    json.dump(config, stream, indent=2, allow_nan=False)
                    stream.write("\n")
            result = {"ok": True, "command": "init", "output": str(destination), "dry_run": args.dry_run}
            if not args.manifest:
                result.update(label_notice(config))
        elif args.command == "validate":
            result = validate_record(read_file(args.batch), args.config)
        else:
            result = _run_doctor(config_file(args.config))
    except ManifestError as exc:
        result = {
            "ok": False,
            "error": {
                "code": exc.code,
                "path": exc.path,
                "message": exc.message,
                "retryable": getattr(exc, "retryable", False),
            },
        }
        print(json.dumps(result) if args.json else str(exc), file=sys.stderr)
        return 3 if getattr(exc, "retryable", False) else 1
    except _DoctorUnavailable as exc:
        error = str(exc)
        print(json.dumps({"ok": False, "error": error}) if args.json else error, file=sys.stderr)
        return 3
    except (HTTPError, URLError, TimeoutError, ConnectionError):
        error = "server_unreachable_or_not_ready: check the URL, TLS and maintenance status in the panel"
        print(json.dumps({"ok": False, "error": error}) if args.json else error, file=sys.stderr)
        return 3
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        # jsonschema and contract errors report paths, never event property values.
        error = str(exc) if not isinstance(exc, json.JSONDecodeError) else "invalid_json: check the input file"
        if args.command == "verify-export" and not args.json:
            error = "FAIL  Invalid input: " + safe_text(error)
        print(json.dumps({"ok": False, "error": error}) if args.json else error, file=sys.stderr)
        return 1
    if not args.json and "label_status" in result:
        print(result.get("warning", "FINAL: the data label is frozen."), file=sys.stderr)
    print(json.dumps(result) if args.json else _format_human(args.command, result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
