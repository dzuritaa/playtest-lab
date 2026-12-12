# /// script
# requires-python = ">=3.11"
# dependencies = ["jsonschema==4.23.0"]
# ///
"""Offline data-label verifier. No Django, database, upload or network calls."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1]))

from playtest_lab.cli import main as cli_main  # noqa: E402
from playtest_lab.label import verify_export  # noqa: E402


def self_test():
    folder = ROOT / "label-1"
    label = json.loads((folder / "label.json").read_text())
    manifest = json.loads((folder / "manifest.json").read_text())
    for case in manifest:
        result = verify_export(label, json.loads((folder / case["file"]).read_text()))
        assert result["verdict"] == case["verdict"], case["file"]
        assert sorted(item["code"] for item in result["findings"]) == sorted(case["findings"]), case["file"]
    assert "django" not in sys.modules, "Offline verifier imported Django"
    print(f"PASS {len(manifest)} synthetic export fixtures; Django not imported; nothing uploaded.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", nargs="?")
    parser.add_argument("--label")
    parser.add_argument("--expect-sha256")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        try:
            self_test()
        except (AssertionError, ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0
    if not args.export or not args.label:
        parser.error("Provide EXPORT --label FILE or --self-test")
    command = ["verify-export", args.export, "--label", args.label]
    if args.expect_sha256:
        command += ["--expect-sha256", args.expect_sha256]
    if args.json:
        command.append("--json")
    return cli_main(command)


if __name__ == "__main__":
    raise SystemExit(main())
