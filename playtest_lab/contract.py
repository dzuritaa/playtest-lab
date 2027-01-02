"""Shared offline/runtime contract validation. No Django or database access."""

from functools import lru_cache
import json
import math

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from .contract_limits import LIMITS as LIMITS
from .contract_limits import ROOT as ROOT
from .contract_limits import compact as compact
from .registry import descriptor, legacy_default

ENVELOPE = json.loads((ROOT / "v1/envelope.schema.json").read_text())
SCHEMAS = Registry().with_resource(ENVELOPE["$id"], Resource.from_contents(ENVELOPE))


@lru_cache(maxsize=64)
def validator_for(path):
    schema = json.loads(path.read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, registry=SCHEMAS)


class InvalidJSON(ValueError):
    pass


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


def _check_strings_and_depth(value):
    """Reject NUL bytes and lone surrogates while computing JSON nesting depth in one pass."""
    if isinstance(value, str):
        if "\x00" in value:
            raise InvalidJSON("invalid_json")
        if not value.isascii():
            value.encode("utf-8")
        return 1
    if isinstance(value, dict):
        max_child = 0
        for key, child in value.items():
            if "\x00" in key:
                raise InvalidJSON("invalid_json")
            if not key.isascii():
                key.encode("utf-8")
            child_depth = _check_strings_and_depth(child)
            if child_depth > max_child:
                max_child = child_depth
        return 1 + max_child
    if isinstance(value, list):
        max_child = 0
        for child in value:
            child_depth = _check_strings_and_depth(child)
            if child_depth > max_child:
                max_child = child_depth
        return 1 + max_child
    return 1


def reject_nul(value):
    _check_strings_and_depth(value)


def validate_bytes(raw, *, allow_retired=False):
    """Check raw-byte limits, strict JSON, shape and within-batch invariants only."""
    if len(raw) > LIMITS["max_body_bytes"]:
        raise ValueError("body_too_large")
    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=unique_keys, parse_constant=reject_constant, parse_float=finite_float
        )
    except (ValueError, UnicodeError, RecursionError):
        raise InvalidJSON("invalid_json") from None
    try:
        tree_depth = _check_strings_and_depth(value)
    except (UnicodeError, RecursionError):
        raise InvalidJSON("invalid_json") from None
    if isinstance(value, dict) and "schema_version" in value and value["schema_version"] != "1.0":
        raise ValueError("unsupported_version")
    if tree_depth > LIMITS["max_json_depth"]:
        raise ValueError("json_too_deep")

    default_adapter = legacy_default()
    if isinstance(value, dict) and default_adapter:
        value.setdefault("adapter", default_adapter)
    adapter_name = value.get("adapter", default_adapter) if isinstance(value, dict) else default_adapter
    adapter = descriptor(adapter_name)
    if adapter.status == "retired" and not allow_retired:
        raise ValueError("unsupported_version")
    validator = validator_for(adapter.schema_path)
    error = next(validator.iter_errors(value), None)
    if error:
        # Report the field path, not the payload or caller-supplied values.
        location = "/".join(str(part) for part in error.absolute_path) or "/"
        raise ValueError(f"schema_invalid at {location} ({error.validator})")
    adapter.implementation.validate_batch(value)
    return value
