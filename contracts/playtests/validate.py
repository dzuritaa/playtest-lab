# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.23.0"]
# ///
"""Offline contract checker; no Django setup, network calls, database or receiver.

Examples (from the repository root):
  uv run --script contracts/playtests/validate.py --self-test
  uv run --script contracts/playtests/validate.py --json contracts/playtests/v1/fixtures/new-run.json
Exit codes: 0 valid, 1 rejected input/self-test failure, 2 usage/dependency error.
"""

import argparse
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1]))
try:
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError, ValidationError

    from apps.playtests.contract import LIMITS, compact, validate_bytes
except ImportError:
    print("Run with: uv run --script contracts/playtests/validate.py --self-test", file=sys.stderr)
    raise SystemExit(2)


def validate_file(path, *, allow_retired=False):
    with Path(path).open("rb") as stream:
        return validate_bytes(stream.read(LIMITS["max_body_bytes"] + 1), allow_retired=allow_retired)


# Manifest keys that describe streams, in addition to valid/invalid/not batches:
#   synthetic_stream, engine_stream, ordered_stream: one list of batch files;
#   partial_streams, engine_streams: lists of {"batches": [...]} entries;
#   valid_streams: files holding a JSON list of batches.
STREAM_FILE_LISTS = ("synthetic_stream", "engine_stream", "ordered_stream")
STREAM_ENTRIES = ("partial_streams", "engine_streams")


def historical_file(path):
    return validate_file(path, allow_retired=True)


def manifest_streams(manifest, folder):
    for key in STREAM_FILE_LISTS:
        if key in manifest:
            yield key, [historical_file(folder / name) for name in manifest[key]]
    for key in STREAM_ENTRIES:
        for entry in manifest.get(key, []):
            yield key, [historical_file(folder / name) for name in entry["batches"]]
    for name in manifest.get("valid_streams", []):
        yield (
            "valid_streams",
            [validate_bytes(compact(batch), allow_retired=True) for batch in json.loads((folder / name).read_text())],
        )


def check_stream(adapter, key, batches):
    """Validate each run of a fixture stream as ingestion would store it.

    Identical retried events are dropped first, as ingestion deduplicates them. A
    stream reports gaps exactly when it carries a ``capture_gap`` marker: committed
    fixture streams never miss sequences.
    """
    runs: dict[tuple[str, str], dict[str, tuple[str, dict[str, Any]]]] = {}
    for batch in batches:
        events = runs.setdefault((batch["run_id"], batch["coverage"]), {})
        for event in batch["events"]:
            item = (batch["session_id"], event)
            if events.setdefault(event["event_id"], item) != item:
                raise AssertionError(f"{adapter.name} {key}: event {event['event_id']} changed between batches")
    for (_, coverage), events in runs.items():
        items = sorted(events.values(), key=lambda item: item[1]["sequence"])
        has_gaps = adapter.implementation.validate_stream(items, coverage)
        marked = any(event["type"] == "capture_gap" for _, event in items)
        assert bool(has_gaps) == marked, f"{adapter.name} {key}: has_gaps={has_gaps}, capture_gap={marked}"
    return len(runs)


def check_response_contract():
    receipt = json.loads((ROOT / "v1/receipt.schema.json").read_text())
    assert receipt["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(receipt)
    assert receipt["properties"]["accepted_events"]["maximum"] == LIMITS["max_events_per_batch"]
    errors = json.loads((ROOT / "v1/errors.json").read_text())
    Draft202012Validator(
        {
            "type": "object",
            "minProperties": 1,
            "propertyNames": {"pattern": "^[a-z][a-z0-9_]*$"},
            "additionalProperties": {
                "type": "object",
                "required": ["statuses", "action", "retry_after"],
                "additionalProperties": False,
                "properties": {
                    "statuses": {
                        "type": "array",
                        "minItems": 1,
                        "uniqueItems": True,
                        "items": {"type": "integer", "minimum": 400, "maximum": 599},
                    },
                    "action": {"enum": ["retry", "split", "stop"]},
                    "retry_after": {"type": "boolean"},
                },
            },
        }
    ).validate(errors)


def self_test():
    check_response_contract()
    assert not any(
        key.startswith(("requests_", "max_project_")) or key in {"page_size", "max_page_size", "cohort_limit"}
        for key in LIMITS
    ), "Server policy must not be published as wire ceilings"
    envelope = json.loads((ROOT / "v1/envelope.schema.json").read_text())
    assert envelope["properties"]["events"]["maxItems"] == LIMITS["max_events_per_batch"]
    assert envelope["properties"]["comment"]["properties"]["text"]["maxLength"] == LIMITS["max_comment_characters"]
    assert envelope["$defs"]["event"]["properties"]["sequence"]["maximum"] == LIMITS["max_sequence"]
    for clock in envelope["$defs"]["clock"]["properties"].values():
        assert clock["maximum"] == LIMITS["max_clock_ms"]
    rejected = 0
    for name, raw in (
        ("duplicate-json-key", b'{"schema_version":"1.0","schema_version":"1.0"}'),
        ("non-finite", b'{"value":NaN}'),
        ("invalid-utf8", b"\xff"),
        ("invalid-json", b"{"),
        ("oversized-body", b" " * (LIMITS["max_body_bytes"] + 1)),
        ("too-deep", b"[" * 13 + b"0" + b"]" * 13),
    ):
        try:
            validate_bytes(raw)
        except (ValueError, RecursionError):
            rejected += 1
        else:
            raise AssertionError(f"Invalid input accepted: {name}")
    from apps.playtests.adapters import ADAPTERS

    valid_count = streams = 0
    adapter_checks = []
    for name, adapter in ADAPTERS.items():
        folder = adapter.fixtures_path.parent
        fixture_manifest = json.loads(adapter.fixtures_path.read_text())
        for filename in fixture_manifest["valid_batches"]:
            historical_file(folder / filename)
            valid_count += 1
        for key in ("not_batches", "invalid_batches"):
            for filename in fixture_manifest.get(key, []):
                try:
                    historical_file(folder / filename)
                except ValueError:
                    rejected += 1
                else:
                    raise AssertionError(f"Invalid {name} input accepted: {filename}")
        for key, batches in manifest_streams(fixture_manifest, folder):
            if key == "valid_streams":
                valid_count += len(batches)
            streams += check_stream(adapter, key, batches)
        # Optional adapter-owned checks of fixture values (e.g. known totals of a reference run).
        hook = getattr(adapter.implementation, "check_fixtures", None)
        if hook is not None:
            checked = hook(fixture_manifest, folder, historical_file)
            if checked is not None:
                rejected += checked
                adapter_checks.append(name)
    return {
        "valid_batches": valid_count,
        "rejected_cases": rejected,
        "adapters": list(ADAPTERS),
        "streams": streams,
        "adapter_checks": adapter_checks,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--registry", action="append", default=None, help="Additional registry JSON path or module (repeatable)"
    )
    parser.add_argument("paths", nargs="*", type=Path, help="UTF-8 JSON batches to validate")
    parser.add_argument("--self-test", action="store_true", help="Check fixtures and rejection cases offline")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable results")
    args = parser.parse_args()
    if not args.paths and not args.self_test:
        parser.error("Provide batch paths or --self-test")
    if args.registry is not None:
        from apps.playtests.adapters import configure_registries

        try:
            configure_registries(args.registry)
        except (ValueError, TypeError, KeyError, OSError, ImportError, AttributeError) as exc:
            parser.error(str(exc))
    results = []
    if args.self_test:
        try:
            results.append({"input": "self-test", "valid": True, **self_test()})
        except (AssertionError, ValueError, OSError, SchemaError, ValidationError) as exc:
            results.append({"input": "self-test", "valid": False, "error": str(exc)})
    for path in args.paths:
        try:
            batch = validate_file(path)
            results.append({"input": str(path), "valid": True, "events": len(batch["events"])})
        except (ValueError, OSError, RecursionError) as exc:
            results.append({"input": str(path), "valid": False, "error": str(exc)})
    if args.json:
        print(json.dumps(results, ensure_ascii=False))
    else:
        for result in results:
            target = sys.stdout if result["valid"] else sys.stderr
            print(json.dumps(result, ensure_ascii=False), file=target)
    return 0 if all(result["valid"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
