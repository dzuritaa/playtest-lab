"""Canonical exact HTTPS origins shared by model, admission and deployment checks."""

from urllib.parse import urlsplit


def valid_origin(origin):
    if not isinstance(origin, str) or len(origin) > 200 or "*" in origin or any(ch.isspace() for ch in origin):
        return False
    try:
        parsed = urlsplit(origin)
        parsed.port
        return bool(
            parsed.scheme == "https"
            and parsed.hostname
            and origin == f"{parsed.scheme}://{parsed.netloc}"
            and not parsed.username
            and not parsed.password
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False
