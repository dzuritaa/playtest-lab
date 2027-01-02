"""Bounded, declarative telemetry definitions shared by the server and CLI."""

from functools import lru_cache
import json
import math
from typing import Any

from jsonschema import Draft202012Validator

IDENTIFIER = {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,47}$", "not": {"pattern": "[\\r\\n]"}, "maxLength": 48}
DEFAULT_DEFINITION: dict[str, Any] = {"version": 1, "checkpoints": ["intro", "movement", "finish"], "events": []}


def closed(properties, required=None, **extra):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties) if required is None else required,
        "additionalProperties": False,
        **extra,
    }


FIELD_SCHEMA = {
    "oneOf": [
        closed({"name": IDENTIFIER, "type": {"const": "boolean"}}),
        closed(
            {
                "name": IDENTIFIER,
                "type": {"enum": ["number", "integer"]},
                "min": {"type": "number", "minimum": -1e9, "maximum": 1e9},
                "max": {"type": "number", "minimum": -1e9, "maximum": 1e9},
            }
        ),
        closed(
            {
                "name": IDENTIFIER,
                "type": {"const": "enum"},
                "choices": {"type": "array", "items": IDENTIFIER, "minItems": 1, "maxItems": 16, "uniqueItems": True},
            }
        ),
    ]
}
DEFINITION_SCHEMA = closed(
    {
        "version": {"const": 1},
        "checkpoints": {"type": "array", "items": IDENTIFIER, "maxItems": 32, "uniqueItems": True},
        "events": {
            "type": "array",
            "maxItems": 24,
            "items": closed(
                {
                    "name": IDENTIFIER,
                    "fields": {"type": "array", "maxItems": 8, "items": FIELD_SCHEMA},
                }
            ),
        },
    }
)


def require_valid(validator, value, label):
    error = next(validator.iter_errors(value), None)
    if error:
        path = "/".join(str(part) for part in error.absolute_path) or "/"
        raise ValueError(f"{label} at {path} ({error.validator})")


def validate_definition(value):
    # Serialize first: Python NaN/Infinity and unusually large documents are not configuration.
    if len(json.dumps(value, allow_nan=False).encode()) > 32768:
        raise ValueError("definition_too_large")
    require_valid(Draft202012Validator(DEFINITION_SCHEMA), value, "definition_invalid")
    if sum(len(event["fields"]) for event in value["events"]) > 96:
        raise ValueError("too_many_properties: maximum 96 per build")
    names = set()
    for event in value["events"]:
        if event["name"] in names:
            raise ValueError("duplicate_event_name")
        names.add(event["name"])
        fields = set()
        for field in event["fields"]:
            if field["name"] in fields:
                raise ValueError("duplicate_field_name")
            fields.add(field["name"])
            if field["type"] in ("integer", "number") and field["min"] > field["max"]:
                raise ValueError("invalid_numeric_bounds")
    return value


class _EventValidator:
    """Fast pure-Python equivalent of closed({name: const, properties: closed(...)}) JSON Schema."""

    __slots__ = ("name", "fields", "field_count")

    def __init__(self, name, fields):
        self.name = name
        self.fields = tuple(fields)
        self.field_count = len(self.fields)

    def is_valid(self, data):
        if not isinstance(data, dict) or len(data) != 2:
            return False
        if data.get("name") != self.name:
            return False
        props = data.get("properties")
        if not isinstance(props, dict) or len(props) != self.field_count:
            return False
        for field_name, kind, arg1, arg2 in self.fields:
            if field_name not in props:
                return False
            val = props[field_name]
            if kind == "boolean":
                if type(val) is not bool:
                    return False
            elif kind == "enum":
                if not isinstance(val, str) or val not in arg1:
                    return False
            elif kind == "integer":
                if type(val) is int:
                    if not (arg1 <= val <= arg2):
                        return False
                elif type(val) is float:
                    if not (math.isfinite(val) and val.is_integer() and arg1 <= val <= arg2):
                        return False
                else:
                    return False
            else:  # "number"
                if type(val) is int:
                    if not (arg1 <= val <= arg2):
                        return False
                elif type(val) is float:
                    if not (math.isfinite(val) and arg1 <= val <= arg2):
                        return False
                else:
                    return False
        return True


@lru_cache(maxsize=128)
def _compiled_definition(encoded):
    definition = validate_definition(json.loads(encoded))
    checkpoints = frozenset(definition["checkpoints"])
    validators = {}
    for event in definition["events"]:
        fields: list[tuple[str, str, Any, Any]] = []
        for field in event["fields"]:
            kind = field["type"]
            if kind == "enum":
                fields.append((field["name"], kind, frozenset(field["choices"]), None))
            elif kind == "boolean":
                fields.append((field["name"], kind, None, None))
            else:
                fields.append((field["name"], kind, field["min"], field["max"]))
        name = event["name"]
        validators[name] = _EventValidator(name, fields)
    return checkpoints, validators


def property_validators(encoded):
    return _compiled_definition(encoded)[1]


def validate_events(definition, events):
    # The cache validates the complete definition on a miss, including unique event names.
    checkpoints, validators = _compiled_definition(json.dumps(definition, sort_keys=True, allow_nan=False))
    for event in events:
        if event["type"] == "checkpoint" and event["data"]["name"] not in checkpoints:
            raise ValueError("checkpoint_not_declared")
        if event["type"] == "custom_event":
            data = event["data"]
            name = data.get("name") if isinstance(data, dict) else None
            validator = validators.get(name) if isinstance(name, str) else None
            if validator is None or not validator.is_valid(data):
                raise ValueError("event_properties_invalid at / (oneOf)")
