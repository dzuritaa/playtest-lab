"""Portable exported settings. No read credentials are ever part of this format."""

from datetime import datetime
from urllib.parse import urlsplit
import uuid

from jsonschema import Draft202012Validator

from .definitions import closed, require_valid, validate_definition, validate_events

CONFIG_SCHEMA = closed(
    {
        "format_version": {"const": 1},
        "server_url": {"type": "string", "maxLength": 2048},
        "adapter": {"const": "standard-1"},
        **{name: {"type": "string", "maxLength": 36} for name in ("build_id", "round_id", "collection_id")},
        "closes_at": {"type": "string", "maxLength": 64},
        "is_test": {"type": "boolean"},
        "definition": {"type": "object"},
        "label_status": {"enum": ["draft", "final"]},
        "label_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$", "minLength": 64, "maxLength": 64},
    },
    required=[
        "format_version",
        "server_url",
        "adapter",
        "build_id",
        "round_id",
        "collection_id",
        "closes_at",
        "is_test",
        "definition",
    ],
)


def validate_server_url(value):
    url = urlsplit(value)
    if (
        url.username
        or url.password
        or url.query
        or url.fragment
        or url.path not in ("", "/")
        or not url.hostname
        or url.scheme not in ("http", "https")
        or (url.scheme == "http" and url.hostname not in ("localhost", "127.0.0.1", "::1"))
    ):
        raise ValueError("server_url_requires_https_or_localhost")
    url.port
    return value


def validate_config(config):
    require_valid(Draft202012Validator(CONFIG_SCHEMA), config, "config_invalid")
    validate_server_url(config["server_url"])
    try:
        for name in ("build_id", "round_id", "collection_id"):
            value = uuid.UUID(config[name])
            if value.version != 4 or str(value) != config[name]:
                raise ValueError("invalid_identifier")
        closing = datetime.fromisoformat(config["closes_at"])
        if closing.utcoffset() is None:
            raise ValueError("closing_time_requires_timezone")
    except (ValueError, AttributeError) as exc:
        raise ValueError("config_invalid_identifier_or_close") from exc
    validate_definition(config["definition"])
    return config


def validate_configured_batch(config, batch):
    validate_config(config)
    if any(batch[name] != config[name] for name in ("adapter", "collection_id", "round_id", "build_id")):
        raise ValueError("batch_does_not_match_configuration")
    validate_events(config["definition"], batch["events"])
