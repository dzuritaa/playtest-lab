"""Bounded HTTP client for the authenticated configuration API (no redirects)."""

import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .manifest import ManifestError


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RemoteError(ManifestError):
    def __init__(self, code, path="/", *, retryable=False):
        self.retryable = retryable
        super().__init__(code, path, "Check API access, configuration and server status.")


def request(manifest, suffix, *, token_file=None, payload=None):
    path = token_file or os.environ.get("PLAYTEST_TOKEN_FILE")
    if not path:
        raise RemoteError("token_file_required")
    try:
        with Path(path).open(encoding="utf-8") as stream:
            token = stream.read(129).strip()
    except (OSError, UnicodeError) as exc:
        raise RemoteError("token_file_unavailable") from exc
    if not re.fullmatch(r"ptl_[A-Za-z0-9_-]{43}", token):
        raise RemoteError("token_file_invalid")
    url = manifest["server_url"].rstrip("/") + f"/api/playtests/v1/projects/{manifest['project_id']}/" + suffix
    data = None if payload is None else json.dumps(payload, allow_nan=False).encode()
    req = Request(
        url,
        data=data,
        headers={"Authorization": "Bearer " + token, "Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        with build_opener(NoRedirect()).open(req, timeout=15) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise RemoteError("response_too_large")
            result = json.loads(raw)
            if not isinstance(result, dict) or result.get("ok") is not True:
                raise RemoteError("unexpected_api_response")
            return result
    except HTTPError as exc:
        code, location = "remote_request_failed", "/"
        try:
            error = json.loads(exc.read(8192)).get("error", {})
            if isinstance(error, dict) and re.fullmatch(r"[a-z_]{1,64}", error.get("code", "")):
                code = error["code"]
                if isinstance(error.get("path"), str) and len(error["path"]) <= 256:
                    location = error["path"]
        except (ValueError, AttributeError, UnicodeError):
            pass
        raise RemoteError(code, location, retryable=exc.code in (429, 503)) from None
    except (URLError, TimeoutError, ConnectionError, OSError):
        raise RemoteError("server_unreachable", retryable=True) from None
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, ManifestError):
            raise
        raise RemoteError("unexpected_api_response") from None
