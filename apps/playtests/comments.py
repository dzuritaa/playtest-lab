"""Conservative contact redaction; never persist the original free text."""

import re

from .contract_limits import LIMITS

CONTACT = re.compile(
    r"(?P<url>https?://[^\s<>]+|www\.[^\s<>]+)|"
    r"(?P<email>[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,})|"
    r"(?P<uuid>[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})|"
    r"(?P<phone>(?<!\w)\+?\d[\d ()-]{5,}\d(?!\w))",
    re.IGNORECASE,
)


def redact(text):
    result, count = CONTACT.subn("[redacted]", text)
    # Redaction markers can be longer than short contact strings.
    return result[: LIMITS["max_comment_characters"]], bool(count)
