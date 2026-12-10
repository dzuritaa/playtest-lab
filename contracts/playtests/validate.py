# /// script
# requires-python = ">=3.10"
# dependencies = ["jsonschema==4.23.0"]
# ///
"""Offline contract checker; no Django setup, network calls, database or receiver.

Examples (from the repository root):
  uv run --script contracts/playtests/validate.py --self-test
  uv run --script contracts/playtests/validate.py --json contracts/playtests/v1/fixtures/new-run.json
Exit codes: 0 valid, 1 rejected input/self-test failure, 2 usage/dependency error.
"""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1]))
try:
    from apps.playtests.contract import LIMITS, compact, validate_bytes
except ImportError:
    print("Run with: uv run --script contracts/playtests/validate.py --self-test", file=sys.stderr)
    raise SystemExit(2)


def validate_file(path):
    with Path(path).open("rb") as stream:
        return validate_bytes(stream.read(LIMITS["max_body_bytes"] + 1))


def self_test():
    envelope = json.loads((ROOT / "v1/envelope.schema.json").read_text())
    assert envelope["properties"]["events"]["maxItems"] == LIMITS["max_events_per_batch"]
    assert envelope["properties"]["comment"]["properties"]["text"]["maxLength"] == LIMITS["max_comment_characters"]
    assert envelope["$defs"]["event"]["properties"]["sequence"]["maximum"] == LIMITS["max_sequence"]
    for clock in envelope["$defs"]["clock"]["properties"].values():
        assert clock["maximum"] == LIMITS["max_clock_ms"]
    fixtures = ROOT / "v1/fixtures"
    manifest = json.loads((fixtures / "manifest.json").read_text())
    for name in manifest["valid_batches"]:
        validate_file(fixtures / name)
    rejected = 0
    for name in manifest["not_batches"]:
        try:
            validate_file(fixtures / name)
        except ValueError:
            rejected += 1
        else:
            raise AssertionError(f"Legacy input wrongly accepted: {name}")
    original = validate_file(fixtures / "new-run.json")
    mutations = []

    def case(name, mutate):
        changed = deepcopy(original)
        mutate(changed)
        mutations.append((name, compact(changed)))

    case("unsupported-version", lambda x: x.update(schema_version="2.0"))
    case("unknown-top-level", lambda x: x.update(email="test@example.invalid"))
    case("unknown-event-field", lambda x: x["events"][0].update(extra=True))
    case("invalid-difficulty", lambda x: x["events"][0]["data"].update(difficulty="expert"))
    case("invalid-region", lambda x: x["events"][2]["data"].update(region="moon"))
    case("missing-field", lambda x: x.pop("tester_id"))
    case("negative-clock", lambda x: x["events"][0]["clock"].update(simulation_ms=-1))
    case("clock-mismatch", lambda x: x["events"][0]["clock"].update(elapsed_ms=1))
    case("negative-spend", lambda x: x["events"][3]["data"]["spent"].update(influence=-30))
    case("duplicate-sequence", lambda x: x["events"][1].update(sequence=1))
    case("duplicate-id", lambda x: x["events"][1].update(event_id=x["events"][0]["event_id"]))
    case("unordered-events", lambda x: x["events"].reverse())
    case("clock-reversal", lambda x: x["events"][-1].update(clock=x["events"][0]["clock"]))
    case("wrong-coverage", lambda x: x.update(coverage="partial"))
    case("invalid-session-start", lambda x: x["events"][1]["clock"].update(elapsed_ms=1, planning_ms=1))
    case("too-many-events", lambda x: x.update(events=x["events"] * 13))
    case("invalid-uuid", lambda x: x.update(run_id="not-a-uuid"))
    case("seed-too-long", lambda x: x["events"][0]["data"].update(seed="x" * 65))
    case("action-before-placement", lambda x: x["events"][3].update(phase="placing"))
    case("comment-too-long", lambda x: x.update(comment={"comment_id": x["batch_id"], "text": "x" * 1001}))
    case("comment-without-id", lambda x: x.update(comment={"text": "example"}))
    mutations.extend(
        [
            ("duplicate-json-key", b'{"schema_version":"1.0","schema_version":"1.0"}'),
            ("non-finite", b'{"value":NaN}'),
            ("invalid-utf8", b"\xff"),
            ("invalid-json", b"{"),
            ("oversized-body", b" " * (LIMITS["max_body_bytes"] + 1)),
            ("too-deep", b"[" * 13 + b"0" + b"]" * 13),
        ]
    )
    for name, raw in mutations:
        try:
            validate_bytes(raw)
        except (ValueError, RecursionError):
            rejected += 1
        else:
            raise AssertionError(f"Invalid input accepted: {name}")
    # Keep the new adapter's committed Unity exports and rejection fixtures executable.
    v4 = ROOT / "awakening-4/fixtures"
    v4_manifest = json.loads((v4 / "manifest.json").read_text())
    from apps.playtests.adapters.awakening4 import validate_stream

    v4_batches = [validate_file(v4 / name) for name in v4_manifest["synthetic_stream"]]
    validate_stream([(batch["session_id"], event) for batch in v4_batches for event in batch["events"]], "from_start")
    for engine in v4_manifest.get("engine_streams", []):
        exports = [validate_file(v4 / name) for name in engine["batches"]]
        assert not validate_stream(
            [(batch["session_id"], event) for batch in exports for event in batch["events"]], engine["coverage"]
        )
    v5 = ROOT / "awakening-5/fixtures"
    v5_manifest = json.loads((v5 / "manifest.json").read_text())
    from apps.playtests.adapters.awakening5 import validate_stream as validate_v5_stream

    for stream in [
        {"batches": v5_manifest["synthetic_stream"], "coverage": "from_start"},
        *v5_manifest["partial_streams"],
        *v5_manifest.get("engine_streams", []),
    ]:
        bodies = [validate_file(v5 / name) for name in stream["batches"]]
        assert not validate_v5_stream(
            [(body["session_id"], event) for body in bodies for event in body["events"]], stream["coverage"]
        )
    v6 = ROOT / "awakening-6/fixtures"
    v6_manifest = json.loads((v6 / "manifest.json").read_text())
    from apps.playtests.adapters.awakening6 import validate_stream as validate_v6_stream

    for stream in [
        {"batches": v6_manifest["synthetic_stream"], "coverage": "from_start"},
        *v6_manifest["partial_streams"],
        *v6_manifest.get("engine_streams", []),
    ]:
        bodies = [validate_file(v6 / name) for name in stream["batches"]]
        assert not validate_v6_stream(
            [(body["session_id"], event) for body in bodies for event in body["events"]], stream["coverage"]
        )
    # Check known timing/choices across two sessions. This is not a receiver simulation.
    batches = [validate_file(fixtures / name) for name in manifest["ordered_stream"]]
    events = [event for batch in batches for event in batch["events"]]
    assert [event["sequence"] for event in events] == list(range(1, 11))
    spent = {
        key: sum(event["data"].get("spent", {}).get(key, 0) for event in events)
        for key in ("influence", "dread", "followers")
    }
    clocks = [batch["events"][-1]["clock"] for batch in batches]
    observed = {
        "distinct_runs": len({b["run_id"] for b in batches}),
        "distinct_sessions": len({b["session_id"] for b in batches}),
        "events": len(events),
        "difficulty": events[0]["data"]["difficulty"],
        "initial_region": events[2]["data"]["region"],
        "first_action": next(e["data"]["action"] for e in events if e["type"] == "action_performed"),
        "spent": spent,
        "simulation_ms": sum(c["simulation_ms"] for c in clocks),
        "planning_ms": sum(c["planning_ms"] for c in clocks),
        "foreground_ms": sum(c["simulation_ms"] + c["planning_ms"] for c in clocks),
        "background_ms": sum(c["background_ms"] for c in clocks),
        "result": events[-1]["data"]["reason"],
    }
    assert observed == manifest["expected_stream"], "Known stream totals changed"
    reference = manifest["reference_stream"]
    source_events = [e for name in reference["batches"] for e in validate_file(fixtures / name)["events"]]
    reference_spent = {
        key: sum(e["data"].get("spent", {}).get(key, 0) for e in source_events)
        for key in ("influence", "dread", "followers")
    }
    assert reference_spent == reference["expected_spent"], "Reference spending disagrees with actual engine export"
    assert source_events[-1]["data"]["outcome"] == reference["expected_result"]
    from apps.playtests.adapters import ADAPTERS

    valid_count = 0
    for name, adapter in ADAPTERS.items():
        fixture_manifest = json.loads(adapter.fixtures_path.read_text())
        for filename in fixture_manifest["valid_batches"]:
            validate_file(adapter.fixtures_path.parent / filename)
            valid_count += 1
        for filename in fixture_manifest.get("valid_streams", []):
            batches = json.loads((adapter.fixtures_path.parent / filename).read_text())
            for batch in batches:
                validate_bytes(compact(batch))
                valid_count += 1
            grouped = {}
            for batch in batches:
                grouped.setdefault((batch["run_id"], batch["coverage"]), []).extend(
                    (batch["session_id"], event) for event in batch["events"]
                )
            for (_, coverage), items in grouped.items():
                adapter.implementation.validate_stream(items, coverage)
        for filename in fixture_manifest.get("invalid_batches", []):
            try:
                validate_file(adapter.fixtures_path.parent / filename)
            except ValueError:
                rejected += 1
            else:
                raise AssertionError(f"Invalid {name} input accepted: {filename}")
    return {
        "valid_batches": valid_count,
        "rejected_cases": rejected,
        "adapters": list(ADAPTERS),
        "known_stream": "passed",
        "engine_reference": "passed",
        "awakening_5_streams": "passed",
        "awakening_6_streams": "passed",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", type=Path, help="UTF-8 JSON batches to validate")
    parser.add_argument("--self-test", action="store_true", help="Check fixtures and rejection cases offline")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable results")
    args = parser.parse_args()
    if not args.paths and not args.self_test:
        parser.error("Provide batch paths or --self-test")
    results = []
    if args.self_test:
        try:
            results.append({"input": "self-test", "valid": True, **self_test()})
        except (AssertionError, ValueError, OSError) as exc:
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
