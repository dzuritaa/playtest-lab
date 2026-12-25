"""Bounded, declarative telemetry definitions shared by the server and CLI."""

from functools import lru_cache
import json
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


@lru_cache(maxsize=128)
def property_validators(encoded):
    definition = validate_definition(json.loads(encoded))
    validators = {}
    for event in definition["events"]:
        properties = {}
        for field in event["fields"]:
            kind = field["type"]
            properties[field["name"]] = (
                {"enum": field["choices"], "type": "string"}
                if kind == "enum"
                else {"type": "boolean"}
                if kind == "boolean"
                else {"type": kind, "minimum": field["min"], "maximum": field["max"]}
            )
        name = event["name"]
        validators[name] = Draft202012Validator(closed({"name": {"const": name}, "properties": closed(properties)}))
    return validators


def validate_events(definition, events):
    # The cache validates the complete definition on a miss, including unique event names.
    validators = property_validators(json.dumps(definition, sort_keys=True, allow_nan=False))
    for event in events:
        if event["type"] == "checkpoint" and event["data"]["name"] not in definition["checkpoints"]:
            raise ValueError("checkpoint_not_declared")
        if event["type"] == "custom_event":
            data = event["data"]
            name = data.get("name") if isinstance(data, dict) else None
            validator = validators.get(name) if isinstance(name, str) else None
            if validator is None or not validator.is_valid(data):
                raise ValueError("event_properties_invalid at / (oneOf)")
