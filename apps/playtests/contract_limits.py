"""Published contract constants and canonical JSON; no adapter or Django imports."""

import calendar
from datetime import timezone as datetime_timezone
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "contracts/playtests"
LIMITS = json.loads((ROOT / "v1/limits.json").read_text())
CLOCK_PARTS = ("simulation_ms", "planning_ms", "background_ms", "excluded_ms")


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def six_months_after(value):
    """Add contract retention months in UTC, clamping the day to the target month."""
    value = value.astimezone(datetime_timezone.utc)
    month_index = value.year * 12 + value.month - 1 + LIMITS["retention_calendar_months"]
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    return value.replace(year=year, month=month, day=min(value.day, calendar.monthrange(year, month)[1]))
