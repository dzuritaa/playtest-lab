"""Build optional, trusted reference-game archives; extract beside manage.py."""

import json
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    shared = ["adapters_builtin/__init__.py", "adapters_builtin/apps.py"]
    for game in ("awakening", "laneheroes"):
        files = [*shared, f"adapters_builtin/{game}.registry.json"]
        files.extend(str(path.relative_to(ROOT)) for path in (ROOT / "adapters_builtin").glob(f"{game}*.py"))
        files.append(f"adapters_builtin/templates/adapters_builtin/{'awakening' if game == 'awakening' else 'lane'}")
        registry = json.loads((ROOT / f"adapters_builtin/{game}.registry.json").read_text())
        for adapter in registry["adapters"].values():
            # The original Awakening contract shares v1 with the core envelope.
            folder = Path(adapter["schema"]).parent.name
            if folder == "v1":
                files.extend(["contracts/playtests/v1/batch.schema.json", "contracts/playtests/v1/fixtures"])
            else:
                files.append(f"contracts/playtests/{folder}")
        with tarfile.open(output / f"playtest-{game}-adapters.tar.gz", "w:gz") as archive:
            for filename in sorted(set(files)):
                archive.add(ROOT / filename, arcname=filename)


if __name__ == "__main__":
    main()
