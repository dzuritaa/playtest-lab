"""Shared offline/runtime contract validation. No Django or database access."""
import json
import math
from pathlib import Path
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2] / "contracts/playtests"
LIMITS = json.loads((ROOT / "v1/limits.json").read_text())
SCHEMA = json.loads((ROOT / "v1/batch.schema.json").read_text())
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA)
LANE_SCHEMA = json.loads((ROOT / "laneheroes-1/batch.schema.json").read_text())
Draft202012Validator.check_schema(LANE_SCHEMA)
LANE_VALIDATOR = Draft202012Validator(LANE_SCHEMA)
AWAKENING_2_SCHEMA = json.loads((ROOT / "awakening-2/batch.schema.json").read_text())
Draft202012Validator.check_schema(AWAKENING_2_SCHEMA)
VALIDATORS = {"awakening-1": VALIDATOR, "awakening-2": Draft202012Validator(AWAKENING_2_SCHEMA), "laneheroes-1": LANE_VALIDATOR}
AWAKENING_3_SCHEMA = json.loads((ROOT / "awakening-3/batch.schema.json").read_text())
Draft202012Validator.check_schema(AWAKENING_3_SCHEMA)
VALIDATORS["awakening-3"] = Draft202012Validator(AWAKENING_3_SCHEMA)
AWAKENING_4_SCHEMA = json.loads((ROOT / "awakening-4/batch.schema.json").read_text())
Draft202012Validator.check_schema(AWAKENING_4_SCHEMA)
VALIDATORS["awakening-4"] = Draft202012Validator(AWAKENING_4_SCHEMA)
AWAKENING_5_SCHEMA = json.loads((ROOT / "awakening-5/batch.schema.json").read_text())
Draft202012Validator.check_schema(AWAKENING_5_SCHEMA)
VALIDATORS["awakening-5"] = Draft202012Validator(AWAKENING_5_SCHEMA)
AWAKENING_6_SCHEMA = json.loads((ROOT / "awakening-6/batch.schema.json").read_text())
Draft202012Validator.check_schema(AWAKENING_6_SCHEMA)
VALIDATORS["awakening-6"] = Draft202012Validator(AWAKENING_6_SCHEMA)
CLOCK_PARTS = ("simulation_ms", "planning_ms", "background_ms", "excluded_ms")


class InvalidJSON(ValueError):
    pass


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def reject_constant(_value):
    raise ValueError("Non-finite number")


def finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Non-finite number")
    return result


def depth(value):
    children = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return 1 + max((depth(child) for child in children), default=0)


def validate_bytes(raw):
    """Check raw-byte limits, strict JSON, shape and within-batch invariants only."""
    if len(raw) > LIMITS["max_body_bytes"]:
        raise ValueError("body_too_large")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys, parse_constant=reject_constant, parse_float=finite_float)
    except (ValueError, UnicodeError, RecursionError):
        raise InvalidJSON("invalid_json") from None
    if isinstance(value, dict) and "schema_version" in value and value["schema_version"] != "1.0":
        raise ValueError("unsupported_version")
    if depth(value) > LIMITS["max_json_depth"]:
        raise ValueError("json_too_deep")
    from .adapters import get_adapter
    adapter = get_adapter(value.get("adapter", "awakening-1")) if isinstance(value, dict) else get_adapter("awakening-1")
    # get_adapter has already rejected an adapter outside the registry.
    validator = VALIDATORS[value.get("adapter", "awakening-1")] if isinstance(value, dict) else VALIDATOR
    error = next(validator.iter_errors(value), None)
    if error:
        # Report the field path, not the payload or caller-supplied values.
        location = "/".join(str(part) for part in error.absolute_path) or "/"
        raise ValueError(f"schema_invalid at {location} ({error.validator})")
    adapter.validate_batch(value)
    return value
