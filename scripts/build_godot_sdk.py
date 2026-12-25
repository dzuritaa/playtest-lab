"""Package the Godot editor plugin, runtime and documentation for extraction beside project.godot."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]


def build(output: Path) -> Path:
    output.mkdir(exist_ok=True)
    path = output / "playtest-godot.zip"
    addon = Path("addons/playtest_lab")
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for name in (
            "playtest_client.gd",
            "protocol.gd",
            "autoload.gd",
            "autoload.gd.uid",
            "plugin.cfg",
            "plugin.gd",
            "editor_connection.gd",
            "consent.tscn",
            "consent.gd",
            "trigger.gd",
            "checkpoint.gd",
            "finish.gd",
            "README.md",
        ):
            archive.write(ROOT / "packages/godot" / addon / name, addon / name)
        archive.write(ROOT / "LICENSE", addon / "LICENSE")
    return path


if __name__ == "__main__":
    print(build(ROOT / "dist"))
