"""Single-line text policy shared by labels, settings and registry models."""

import re

# C0/C1, Unicode format controls (including bidi), and line/paragraph separators.
CONTROL_PATTERN = (
    r"[\x00-\x1f\x7f-\x9f\xad\u0600-\u0605\u061c\u06dd\u070f\u0890-\u0891\u08e2"
    r"\u180e\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb"
    r"\U000110bd\U000110cd\U00013430-\U0001343f\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
    r"\U000e0001\U000e0020-\U000e007f]"
)
CONTROL = re.compile(CONTROL_PATTERN)


def safe_text(value):
    """Escape terminal controls even if a caller bypasses schema validation."""
    return CONTROL.sub(lambda match: ascii(match[0])[1:-1], str(value))
