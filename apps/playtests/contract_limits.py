"""Published contract constants and canonical JSON; no adapter or Django imports."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "contracts/playtests"
LIMITS = json.loads((ROOT / "v1/limits.json").read_text())
CLOCK_PARTS = ("simulation_ms", "planning_ms", "background_ms", "excluded_ms")


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
