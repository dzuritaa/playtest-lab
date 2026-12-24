from collections.abc import Mapping
import logging

PRIVATE_PREFIXES = ("/jugar/", "/accounts/signup/", "/playtests/", "/api/playtests/", "/admin/playtests/")


def _contains_private_path(value):
    if not isinstance(value, str):
        return False
    return value.startswith(PRIVATE_PREFIXES) or any(prefix in value for prefix in PRIVATE_PREFIXES)


class PlaytestPrivacyFilter(logging.Filter):
    """Strip private paths, query strings, and exception text from HTTP logs."""

    def filter(self, record):
        request = getattr(record, "request", None)
        path = getattr(request, "path", "")
        referer = getattr(request, "META", {}).get("HTTP_REFERER", "") if request is not None else ""
        args = record.args
        private = path.startswith(PRIVATE_PREFIXES) or _contains_private_path(referer)
        if not private and isinstance(record.msg, str):
            private = _contains_private_path(record.msg)
        if not private and isinstance(args, tuple):
            private = any(_contains_private_path(value) for value in args)
        elif not private and isinstance(args, Mapping):
            private = _contains_private_path(args.get("U", "")) or any(
                _contains_private_path(value) for value in args.values()
            )
        if private:
            status = getattr(record, "status_code", None)
            if status is None and isinstance(args, Mapping):
                status = args.get("s")
            record.msg = "playtest_http_response status=%s"
            record.args = (status if status is not None else "unknown",)
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True
