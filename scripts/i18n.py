"""Compile and verify Django gettext catalogs without requiring system msgfmt."""

import argparse
import ast
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from django.utils.translation.template import templatize
import polib

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCALE_DIR = REPO_ROOT / "locale"
sys.path.insert(0, str(REPO_ROOT))
SCAN_DIRS = ("apps", "config", "templates", "adapters_builtin")
GETTEXT_NAMES = {
    "_",
    "gettext",
    "gettext_lazy",
    "gettext_noop",
    "ugettext",
    "ugettext_lazy",
    "ugettext_noop",
}
NGETTEXT_NAMES = {"ngettext", "ngettext_lazy"}
PGETTEXT_NAMES = {"pgettext", "pgettext_lazy"}
_registries: list[str] | None = None
SKIP_PARTS = {"migrations", "__pycache__", ".venv"}


def _iter_source_files():
    for folder in SCAN_DIRS:
        base = REPO_ROOT / folder
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or any(part in SKIP_PARTS for part in path.parts):
                continue
            if path.suffix in (".py", ".html"):
                yield path


def _extract_from_python(source: str, filename: str) -> set[tuple[str | None, str]]:
    found: set[tuple[str | None, str]] = set()
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = None
        if isinstance(node.func, ast.Name):
            name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            name = node.func.attr
        if name in GETTEXT_NAMES and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value:
                found.add((None, arg.value))
        elif name in PGETTEXT_NAMES and len(node.args) >= 2:
            ctx, msg = node.args[0], node.args[1]
            if (
                isinstance(ctx, ast.Constant)
                and isinstance(ctx.value, str)
                and isinstance(msg, ast.Constant)
                and isinstance(msg.value, str)
                and msg.value
            ):
                found.add((ctx.value, msg.value))
        elif name in NGETTEXT_NAMES and len(node.args) >= 2:
            singular = node.args[0]
            if isinstance(singular, ast.Constant) and isinstance(singular.value, str) and singular.value:
                found.add((None, singular.value))
    return found


_TEMPLATIZE_CALL = re.compile(
    r"""gettext\(\s*((?:u?'(?:\\.|[^'\\])*'|u?"(?:\\.|[^"\\])*")(?:\s*(?:u?'(?:\\.|[^'\\])*'|u?"(?:\\.|[^"\\])*"))*)\s*\)""",
    re.DOTALL,
)


def _extract_from_template(source: str, filename: str) -> set[tuple[str | None, str]]:
    found: set[tuple[str | None, str]] = set()
    templatized = templatize(source, origin=filename)
    for match in _TEMPLATIZE_CALL.finditer(templatized):
        value = ast.literal_eval(match.group(1))
        if isinstance(value, str) and value:
            found.add((None, value))
    return found


def extract_messages() -> set[tuple[str | None, str]]:
    found: set[tuple[str | None, str]] = set()
    for path in _iter_source_files():
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".py":
            found.update(_extract_from_python(text, str(path)))
        else:
            found.update(_extract_from_template(text, str(path)))
    from apps.playtests.adapters import ADAPTERS, configured_registries, registry_documents

    for adapter in ADAPTERS.values():
        found.add((None, adapter.label))
        found.update((None, label) for label in adapter.labels)
        for field in adapter.filter_fields:
            found.add((None, field.label))
            found.update((None, label) for _, label in field.choices)
    for root, _catalog in registry_documents(_registries if _registries is not None else configured_registries()):
        if root == REPO_ROOT / "contracts/playtests":
            continue
        for path in root.rglob("*"):
            if not path.is_file() or any(part in SKIP_PARTS for part in path.parts):
                continue
            if path.suffix == ".py":
                found.update(_extract_from_python(path.read_text(encoding="utf-8"), str(path)))
            elif path.suffix == ".html":
                found.update(_extract_from_template(path.read_text(encoding="utf-8"), str(path)))
    return found


def catalog_files() -> list[Path]:
    return sorted(LOCALE_DIR.glob("*/LC_MESSAGES/*.po"))


def compile_catalogs() -> int:
    files = catalog_files()
    if not files:
        print("No .po files found under locale/", file=sys.stderr)
        return 1
    for po_path in files:
        po = polib.pofile(str(po_path))
        mo_path = po_path.with_suffix(".mo")
        po.save_as_mofile(str(mo_path))
        print(f"Compiled {po_path.relative_to(REPO_ROOT)} -> {mo_path.relative_to(REPO_ROOT)}")
    return 0


def check_catalogs(*, with_makemessages: bool = False) -> int:
    errors: list[str] = []
    files = catalog_files()
    if not files:
        print("ERROR: No .po files found under locale/", file=sys.stderr)
        return 1

    extracted = extract_messages()
    for po_path in files:
        po = polib.pofile(str(po_path))
        mo_path = po_path.with_suffix(".mo")
        if not mo_path.exists():
            errors.append(f"Missing compiled catalog: {mo_path.relative_to(REPO_ROOT)}")
        else:
            expected_bytes = po.to_binary()
            actual_bytes = mo_path.read_bytes()
            if actual_bytes != expected_bytes:
                errors.append(
                    f"Out-of-sync catalog: {mo_path.relative_to(REPO_ROOT)} does not match "
                    f"{po_path.relative_to(REPO_ROOT)} (run `uv run python scripts/i18n.py compile`)."
                )
        untranslated = [entry.msgid for entry in po.untranslated_entries()]
        if untranslated:
            errors.append(
                f"{po_path.relative_to(REPO_ROOT)} has {len(untranslated)} untranslated entries: {untranslated[:5]}"
            )
        fuzzy = [entry.msgid for entry in po.fuzzy_entries()]
        if fuzzy:
            errors.append(f"{po_path.relative_to(REPO_ROOT)} has {len(fuzzy)} fuzzy entries: {fuzzy[:5]}")

        po_keys = {(entry.msgctxt, entry.msgid) for entry in po if not entry.obsolete}
        missing = sorted(extracted - po_keys)
        if missing:
            errors.append(
                f"{po_path.relative_to(REPO_ROOT)} is missing {len(missing)} extracted strings: "
                f"{[msg for _, msg in missing[:10]]}"
            )

    if with_makemessages:
        errors.extend(_check_with_makemessages())

    if errors:
        for line in errors:
            print(f"ERROR: {line}", file=sys.stderr)
        return 1
    print(f"OK: {len(files)} catalog(s) in sync; {len(extracted)} extracted strings covered.")
    return 0


def _check_with_makemessages() -> list[str]:
    errors: list[str] = []
    if shutil.which("xgettext") is None or shutil.which("msgmerge") is None:
        return ["GNU gettext (xgettext/msgmerge) is required for --with-makemessages."]
    with tempfile.TemporaryDirectory() as backup_dir:
        backup_locale = Path(backup_dir) / "locale"
        shutil.copytree(LOCALE_DIR, backup_locale)
        before_keys = {
            po_path.relative_to(LOCALE_DIR): {
                (entry.msgctxt, entry.msgid) for entry in polib.pofile(str(po_path)) if not entry.obsolete
            }
            for po_path in catalog_files()
        }
        try:
            cmd = [
                sys.executable,
                str(REPO_ROOT / "manage.py"),
                "makemessages",
                "--all",
                "--no-location",
                "--ignore",
                ".venv",
                "--ignore",
                "contracts/playtests/evidence",
                "--ignore",
                "scripts",
            ]
            result = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True)
            if result.returncode != 0:
                errors.append(f"makemessages failed: {result.stdout}\n{result.stderr}")
            else:
                for rel_path, old_keys in before_keys.items():
                    updated = polib.pofile(str(LOCALE_DIR / rel_path))
                    new_keys = {(entry.msgctxt, entry.msgid) for entry in updated if not entry.obsolete}
                    added = sorted(new_keys - old_keys)
                    if added:
                        errors.append(
                            f"makemessages added {len(added)} new string(s) to locale/{rel_path}: "
                            f"{[msg for _, msg in added[:10]]}"
                        )
                    untranslated = [entry.msgid for entry in updated.untranslated_entries()]
                    if untranslated:
                        errors.append(
                            f"makemessages left {len(untranslated)} untranslated string(s) in locale/{rel_path}: "
                            f"{untranslated[:10]}"
                        )
        finally:
            shutil.rmtree(LOCALE_DIR)
            shutil.copytree(backup_locale, LOCALE_DIR)
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--registry", action="append", default=None, help="Additional registry path or module (repeatable)"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("extract", help="Print extracted translatable strings as JSON.")
    sub.add_parser("compile", help="Compile all .po catalogs to .mo using polib.")
    check_parser = sub.add_parser("check", help="Verify .po/.mo sync and string coverage.")
    check_parser.add_argument(
        "--with-makemessages",
        action="store_true",
        help="Also run Django makemessages and fail if it would add new strings.",
    )
    args = parser.parse_args()
    global _registries
    _registries = args.registry
    if _registries is not None:
        from apps.playtests.adapters import configure_registries

        configure_registries(_registries)
    if args.command == "extract":
        strings = sorted(msg for _, msg in extract_messages())
        print(json.dumps(strings, ensure_ascii=False, indent=2))
        return 0
    if args.command == "compile":
        return compile_catalogs()
    return check_catalogs(with_makemessages=args.with_makemessages)


if __name__ == "__main__":
    raise SystemExit(main())
