"""Versioned, closed configuration for the CLI and remote configuration API."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import uuid

from jsonschema import Draft202012Validator

from .client_config import validate_server_url
from .definitions import DEFAULT_DEFINITION, DEFINITION_SCHEMA, closed, validate_definition

UUID = {"type": "string", "pattern": "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"}


def text(length):
    return {"type": "string", "minLength": 1, "maxLength": length}


MANIFEST_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "urn:playtest-lab:manifest:1",
    **closed(
        {
            "manifest_version": {"const": 1},
            "server_url": text(2048),
            "project_id": UUID,
            "build": closed(
                {
                    "id": UUID,
                    "label": text(120),
                    "source_revision": text(128),
                    "release_notes": {"type": "string", "maxLength": 4000},
                    "definition": DEFINITION_SCHEMA,
                }
            ),
            "round": closed(
                {
                    "id": UUID,
                    "label": text(120),
                    "question": text(2000),
                    "closes_at": text(64),
                    "is_test": {"type": "boolean"},
                    "browser_origin": {"type": "string", "maxLength": 200},
                    "comments_enabled": {"type": "boolean", "default": False},
                },
                required=["id", "label", "question", "closes_at", "is_test", "browser_origin"],
            ),
        }
    ),
}


class ManifestError(ValueError):
    def __init__(self, code, path="/", message="Check the manifest schema."):
        self.code, self.path, self.message = code, path, message
        super().__init__(f"{code} at {path}: {message}")


def validate_manifest(value):
    error = next(Draft202012Validator(MANIFEST_SCHEMA).iter_errors(value), None)
    if error:
        raise ManifestError("manifest_invalid", "/" + "/".join(map(str, error.absolute_path)))
    try:
        validate_server_url(value["server_url"])
    except ValueError as exc:
        raise ManifestError("server_url_invalid", "/server_url", "Use HTTPS or localhost without credentials.") from exc
    # Preserve semantic checks shared with panel setup (duplicate events/fields, bounds).
    try:
        validate_definition(value["build"]["definition"])
    except ValueError as exc:
        raise ManifestError("definition_invalid", "/build/definition", str(exc)) from exc
    try:
        closing = datetime.fromisoformat(value["round"]["closes_at"])
        if closing.utcoffset() is None:
            raise ValueError
        for key in (value["project_id"], value["build"]["id"], value["round"]["id"]):
            uuid.UUID(key)
    except ValueError as exc:
        raise ManifestError("closing_time_invalid", "/round/closes_at", "Use an ISO date with timezone.") from exc
    return value


def new_manifest(server_url, project_id):
    """Local authoring template with stable IDs and a valid upcoming round window."""
    return validate_manifest(
        {
            "manifest_version": 1,
            "server_url": server_url,
            "project_id": project_id,
            "build": {
                "id": str(uuid.uuid4()),
                "label": "Development build",
                "source_revision": "revision-1",
                "release_notes": "",
                "definition": deepcopy(DEFAULT_DEFINITION),
            },
            "round": {
                "id": str(uuid.uuid4()),
                "label": "Integration check",
                "question": "Which checkpoints are reached?",
                "closes_at": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
                "is_test": True,
                "comments_enabled": False,
                "browser_origin": "",
            },
        }
    )
