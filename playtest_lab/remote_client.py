"""Bounded HTTP client for the authenticated configuration API (no redirects)."""

import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .manifest import ManifestError

# Human diagnostics are local. Never display a server-provided message or token.
HINTS = {
    "operator_contact_required": "Human rounds need a deletion contact. Set PLAYTESTS_OPERATOR_CONTACT to an HTTPS or mailto URL before opening.",
    "operator_required": "An operator must open or resume rounds for human playtesters in the panel or admin.",
    "round_conflict": "This round ID has different settings. Check the saved round and use a new ID for a different round.",
    "build_conflict": "This build ID has different settings. Check the saved build and use a new ID for a changed build.",
    "round_window_invalid": "The closing time is outside the allowed window. Set closes_at within the next 30 days.",
    "round_unavailable": "The round was not found in this project. Check the project and round IDs.",
    "project_mismatch": "The manifest targets another project. Check project_id before applying it.",
    "configuration_invalid": "The server rejected these settings. Check field limits, round dates and frozen settings.",
    "manifest_invalid": "The manifest does not match the server schema. Compare it with playtest schema.",
    "definition_invalid": "The build definition is invalid. Check event names, field types and bounds.",
    "server_url_invalid": "The server URL is invalid. Use HTTPS or localhost without credentials.",
    "closing_time_invalid": "The closing time is invalid. Include the date, time and time zone in closes_at.",
    "authentication_required": "The token is missing, expired or revoked. Use a valid project token file.",
    "scope_denied": "The token lacks access. Check its project and read or configure scope.",
    "token_file_required": "No credential file was specified. Set --token-file to its path.",
    "token_file_unavailable": "The credential file cannot be read. Check its path and permissions.",
    "token_file_invalid": "The credential file is malformed. Use the original project token file.",
    "server_error": "The server returned an HTTP 5xx error. Wait and retry with the same IDs, or check server logs.",
    "server_unreachable": "The server could not be reached (network, DNS, or TLS error). Check server_url, TLS and network access.",
    "invalid_query": "The request parameters are invalid. Check CLI and server versions.",
    "body_too_large": "The manifest exceeds 64 KiB. Reduce the build definition or release notes.",
    "json_required": "The server requires uncompressed JSON. Check the request headers.",
    "invalid_json": "The request is not valid JSON. Validate the file before sending it.",
    "origin_denied": "The web origin was rejected. Match the round's HTTPS origin and PLAYTESTS_ALLOWED_ORIGINS.",
    "collection_disabled": "Server collection is disabled. Ask the operator to check PLAYTESTS_COLLECTION_ENABLED.",
    "collection_unavailable": "The collection was not found. Check the downloaded configuration for this round.",
    "method_not_allowed": "The endpoint rejected the HTTP method. Check the API URL and CLI version.",
    "content_conflict": "An ID was reused with different content. Retry only the original, unchanged batch.",
    "session_conflict": "Session data conflicts with earlier uploads. Check session IDs and event order.",
    "clock_reversal": "The session clock moved backwards. Check timestamps and session boundaries.",
    "collection_closed": "The upload window ended or access was revoked. Stop sending to this collection.",
    "tester_erased": "This tester's data was erased. Stop retries and discard pending uploads for this tester.",
    "run_expired": "The run expired. Stop retrying its uploads.",
    "payload_too_large": "The batch exceeds the upload limit. Split it into smaller batches.",
    "unsupported_media_type": "The upload format is unsupported. Send application/json.",
    "schema_invalid": "The batch does not match the schema. Run playtest validate with the round configuration.",
    "unsupported_version": "The server does not support this version. Check the adapter and client versions.",
    "quota_exceeded": "The upload quota was reached. Wait for Retry-After before retrying.",
    "collection_paused": "Collection is paused. Check the server switch, project and round before retrying.",
    "storage_unavailable": "Server storage is unavailable. Wait and retry with the same IDs.",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RemoteError(ManifestError):
    def __init__(self, code, path="/", *, retryable=False, hint_code=None):
        self.retryable = retryable
        self.hint_code = hint_code
        super().__init__(code, path, "Check API access, configuration and server status.")

    def __str__(self):
        # Keep the existing JSON message and exit codes for automation.
        hint = HINTS.get(self.hint_code or self.code, self.message)
        return f"{self.code} at {self.path}: {hint}"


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
            # Configuration errors are objects, ingestion errors are plain codes.
            candidate = error.get("code") if isinstance(error, dict) else error
            if isinstance(candidate, str) and candidate in HINTS:
                code = candidate
                pointer = error.get("path") if isinstance(error, dict) else None
                if (
                    isinstance(pointer, str)
                    and len(pointer) <= 256
                    and re.fullmatch(
                        r"/(?:manifest_version|server_url|project_id|build|round|browser_origin|closes_at)"
                        r"(?:/(?:id|label|source_revision|release_notes|definition|question|closes_at|is_test|"
                        r"browser_origin|comments_enabled|version|checkpoints|events|fields|name|type|min|max|choices|[0-9]{1,3}))*",
                        pointer,
                    )
                ):
                    location = pointer
        except (ValueError, AttributeError, RecursionError):
            pass
        is_server_error = 500 <= exc.code < 600
        hint_code = "server_error" if code == "remote_request_failed" and is_server_error else None
        raise RemoteError(
            code,
            location,
            retryable=exc.code == 429 or is_server_error,
            hint_code=hint_code,
        ) from None
    except (URLError, TimeoutError, ConnectionError, OSError):
        raise RemoteError("server_unreachable", retryable=True) from None
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, ManifestError):
            raise
        raise RemoteError("unexpected_api_response") from None
