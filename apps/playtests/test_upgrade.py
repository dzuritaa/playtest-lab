"""Migration safety checks: self-contained data migrations stay in parity with live helpers."""

import ast
import importlib
from pathlib import Path

from django.test import SimpleTestCase

from .comments import redact as live_redact
from .contract_limits import LIMITS
from .ingestion import canonical, digest


class Migration0006SelfContainedTests(SimpleTestCase):
    """Ensure migration 0006 imports no live app modules and stays in parity with live helpers."""

    def test_migration_0006_has_no_live_app_imports(self):
        path = Path(__file__).resolve().parent / "migrations" / "0006_redact_legacy_comments.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith(("apps.", "config.")), alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertFalse(node.module.startswith(("apps.", "config.")), node.module)

    def test_migration_0006_helpers_match_live_contract_helpers(self):
        mig = importlib.import_module("apps.playtests.migrations.0006_redact_legacy_comments")
        self.assertEqual(mig.MAX_COMMENT_CHARACTERS, LIMITS["max_comment_characters"])
        samples = [
            "Plain comment with UTF-8: café 日本語",
            "Reach me at player@example.invalid or https://example.com/path",
            "Call +1 (555) 123-4567 or www.example.org",
            "UUID 11111111-2222-4333-8444-555555555555 inside text",
            "x" * 1050,
            "a@b.co " * 200,
        ]
        for text in samples:
            with self.subTest(sample=text[:40]):
                self.assertEqual(mig._redact(text), live_redact(text))
                payload = {"comment_id": "11111111-2222-4333-8444-555555555555", "text": text, "n": 1.0}
                self.assertEqual(mig._canonical(payload), canonical(payload))
                self.assertEqual(mig._digest(payload), digest(payload))
