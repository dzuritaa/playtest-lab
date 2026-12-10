import logging


class PlaytestPrivacyFilter(logging.Filter):
    """Strip private paths and exception text from Django HTTP logs only."""
    def filter(self, record):
        path = getattr(getattr(record, "request", None), "path", "")
        args = record.args if isinstance(record.args, tuple) else ()
        private = path.startswith(("/playtests/", "/api/playtests/")) or any(
            isinstance(value, str) and (" /playtests/" in value or " /api/playtests/" in value) for value in args)
        if private:
            record.msg = "playtest_http_response status=%s"
            record.args = (getattr(record, "status_code", "unknown"),)
            record.exc_info = None
            record.exc_text = None
        return True
