"""Build one native executable. Run with uv run --with pyinstaller==6.17.0 scripts/build_cli.py."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    catalog = json.loads((ROOT / "contracts/playtests/registry.json").read_text())
    with tempfile.TemporaryDirectory(prefix="playtest-cli-build-") as temporary:
        command = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onefile",
            "--name",
            "playtest",
            "--exclude-module",
            "django",
            "--paths",
            str(ROOT),
            "--distpath",
            str(ROOT / "dist"),
            "--workpath",
            str(Path(temporary) / "work"),
            "--specpath",
            temporary,
        ]
        for source, destination in (
            ("contracts/playtests/registry.json", "contracts/playtests"),
            ("contracts/playtests/v1/envelope.schema.json", "contracts/playtests/v1"),
            ("contracts/playtests/v1/limits.json", "contracts/playtests/v1"),
            ("contracts/playtests/standard-1", "contracts/playtests/standard-1"),
        ):
            command.extend(["--add-data", str(ROOT / source) + os.pathsep + destination])
        for module in sorted({item["module"] for item in catalog["adapters"].values()}):
            command.extend(["--hidden-import", module])
        command.append(str(ROOT / "scripts/playtest.py"))
        return subprocess.call(command, cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
