"""Developer CLI. Also packaged as a standalone executable with its runtime."""

import argparse
import json
from pathlib import Path
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from jsonschema import Draft202012Validator

from apps.playtests.contract import reject_constant, unique_keys, validate_bytes
from apps.playtests.contract_limits import compact

from .client_config import validate_config, validate_configured_batch
from .definitions import closed, require_valid
from .standard import validate_stream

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


def validate_record(raw, config_path):
    document = json.loads(raw, object_pairs_hook=unique_keys, parse_constant=reject_constant)
    exported = isinstance(document, dict) and "batches" in document
    if exported:
        require_valid(
            Draft202012Validator(
                closed(
                    {
                        "format_version": {"const": 1},
                        "configuration": {"type": "object"},
                        "history_omitted": {"type": "integer", "minimum": 0},
                        "batches": {"type": "array", "maxItems": 1024, "items": {"type": "object"}},
                    }
                )
            ),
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
    runs: dict[tuple[str, str, str], dict[str, tuple[str, dict[str, Any]]]] = {}
    for value in batches:
        batch = validate_bytes(compact(value))
        validate_configured_batch(config, batch)
        key = (batch["tester_id"], batch["run_id"], batch["coverage"])
        events = runs.setdefault(key, {})
        for event in batch["events"]:
            item = (batch["session_id"], event)
            if events.setdefault(event["event_id"], item) != item:
                raise ValueError("conflicting_local_event")
    gaps = 0
    for (_, _, coverage), events in runs.items():
        gaps += int(validate_stream(list(events.values()), coverage))
    return {
        "ok": True,
        "command": "validate",
        "events": sum(len(events) for events in runs.values()),
        "batches": len(batches),
        "runs_with_gaps": gaps,
        "history_omitted": document["history_omitted"] if exported else 0,
        "uploaded": False,
    }


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="playtest", description="Configure and diagnose a Unity playtest without a Python or Django project."
    )
    parser.add_argument("--json", action="store_true", help="Machine-readable results; diagnostics go to stderr.")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Copy exported public settings into a local project; never overwrite files.")
    init.add_argument("--from", dest="source", required=True, help="Configuration JSON downloaded from the panel.")
    init.add_argument("--output", default="playtest.json")
    init.add_argument("--dry-run", action="store_true")
    validate = sub.add_parser(
        "validate", help="Validate a batch locally against the exact build definition. Nothing is uploaded."
    )
    validate.add_argument("batch", help="JSON batch or Unity local export, or - for stdin.")
    validate.add_argument(
        "--config",
        help="Public settings JSON; defaults to playtest.json for a batch, or settings embedded in a local export.",
    )
    doctor = sub.add_parser("doctor", help="Check configuration and public server readiness; no telemetry is uploaded.")
    doctor.add_argument("--config", default="playtest.json")
    for command in (init, validate, doctor):
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            config = config_file(args.source)
            destination = Path(args.output)
            if destination.exists():
                raise ValueError("output_exists: choose another --output; existing files are preserved")
            if not args.dry_run:
                with destination.open("x", encoding="utf-8") as stream:
                    json.dump(config, stream, indent=2, allow_nan=False)
                    stream.write("\n")
            result = {"ok": True, "command": "init", "output": str(destination), "dry_run": args.dry_run}
        elif args.command == "validate":
            result = validate_record(read_file(args.batch), args.config)
        else:
            config = config_file(args.config)
            request = Request(config["server_url"].rstrip("/") + "/readyz/", headers={"Accept": "application/json"})
            with build_opener(NoRedirect()).open(request, timeout=5) as response:
                body = response.read(16385)
                if len(body) > 16384:
                    raise ValueError("unexpected_readiness_response")
                health = json.loads(body)
                if not isinstance(health, dict) or health.get("status") != "ok":
                    raise ValueError("unexpected_readiness_response")
            result = {
                "ok": True,
                "command": "doctor",
                "scope": "configuration_and_public_readiness",
                "message": "Configuration valid; server ready. Check round permissions, pause state and first receipt in the panel.",
            }
    except (HTTPError, URLError, TimeoutError, ConnectionError):
        error = "server_unreachable_or_not_ready: check the URL, TLS and maintenance status in the panel"
        print(json.dumps({"ok": False, "error": error}) if args.json else error, file=sys.stderr)
        return 3
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        # jsonschema and contract errors report paths, never event property values.
        error = str(exc) if not isinstance(exc, json.JSONDecodeError) else "invalid_json: check the input file"
        print(json.dumps({"ok": False, "error": error}) if args.json else error, file=sys.stderr)
        return 1
    print(json.dumps(result) if args.json else result.get("message", f"OK: {args.command}"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
