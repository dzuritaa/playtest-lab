"""Portable CLI checks; run with python -m unittest discover -s tests."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

from playtest_lab.cli import main
from playtest_lab.definitions import DEFAULT_DEFINITION

ROOT = Path(__file__).resolve().parents[1]


class CliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.batch = json.loads((ROOT / "contracts/playtests/standard-1/batch.json").read_text())
        self.config = {
            "format_version": 1,
            "server_url": "https://playtests.example.invalid",
            "adapter": "standard-1",
            **{key: self.batch[key] for key in ("collection_id", "build_id", "round_id")},
            "closes_at": "2030-01-01T00:00:00+00:00",
            "is_test": True,
            "definition": deepcopy(DEFAULT_DEFINITION),
        }
        self.source = self.folder / "configuration with spaces.json"
        self.source.write_text(json.dumps(self.config))

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main(["--json", *map(str, args)])
        return result, out.getvalue(), err.getvalue()

    def test_init_dry_run_and_no_overwrite(self):
        output = self.folder / "playtest.json"
        self.assertEqual(self.call("init", "--from", self.source, "--output", output, "--dry-run")[0], 0)
        self.assertFalse(output.exists())
        self.assertEqual(self.call("init", "--from", self.source, "--output", output)[0], 0)
        status, out, err = self.call("init", "--from", self.source, "--output", output)
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertIn("output_exists", json.loads(err)["error"])
        self.assertEqual(json.loads(output.read_text()), self.config)

    def test_validation_uses_exact_definition_and_config_identity(self):
        batch = self.folder / "batch.json"
        batch.write_text(json.dumps(self.batch))
        status, out, _ = self.call("validate", batch, "--config", self.source)
        self.assertEqual(status, 0)
        self.assertFalse(json.loads(out)["uploaded"])
        self.batch["events"][1]["data"]["name"] = "undeclared"
        batch.write_text(json.dumps(self.batch))
        self.assertEqual(self.call("validate", batch, "--config", self.source)[0], 1)
        self.batch["events"][1]["data"]["name"] = "intro"
        self.batch["round_id"] = self.batch["run_id"]
        batch.write_text(json.dumps(self.batch))
        self.assertEqual(self.call("validate", batch, "--config", self.source)[0], 1)

    def test_doctor_only_reads_public_readiness_and_reports_network_errors(self):
        from urllib.error import URLError

        with patch("playtest_lab.cli.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b'{"status":"ok"}'
            status, out, _ = self.call("doctor", "--config", self.source)
            self.assertEqual(status, 0)
            self.assertIn("public_readiness", json.loads(out)["scope"])
            self.assertEqual(opener.return_value.open.call_args.args[0].get_method(), "GET")
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b"[]"
            self.assertEqual(self.call("doctor", "--config", self.source)[0], 1)
            opener.return_value.open.side_effect = URLError("private detail")
            status, out, err = self.call("doctor", "--config", self.source)
            self.assertEqual(status, 3)
            self.assertNotIn("private detail", err)

    def test_configuration_rejects_credentials_unknown_fields_and_insecure_remote_urls(self):
        for change in (
            {"token": "secret"},
            {"server_url": "http://example.invalid"},
            {"server_url": "https://user:password@example.invalid"},
        ):
            self.source.write_text(json.dumps({**self.config, **change}))
            status, out, err = self.call("doctor", "--config", self.source)
            self.assertEqual(status, 1)
            self.assertNotIn("password", err)

    def test_help_and_usage_exit_codes(self):
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as result:
            main(["--help"])
        self.assertEqual(result.exception.code, 0)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
            main(["unknown"])
        self.assertEqual(result.exception.code, 2)

    def test_local_export_uses_embedded_settings_and_preserves_gap_disclosure(self):
        export = self.folder / "export.json"
        document: dict[str, Any] = {
            "format_version": 1,
            "configuration": self.config,
            "history_omitted": 2,
            "batches": [deepcopy(self.batch)],
        }
        document["batches"][0]["events"] = document["batches"][0]["events"][2:]
        export.write_text(json.dumps(document))
        status, out, err = self.call("validate", export)
        self.assertEqual(status, 0, err)
        self.assertEqual(json.loads(out)["history_omitted"], 2)
        self.assertEqual(json.loads(out)["runs_with_gaps"], 1)
        document["batches"][0]["events"][-1]["data"]["player_name"] = "private"
        export.write_text(json.dumps(document))
        status, _, err = self.call("validate", export)
        self.assertEqual(status, 1)
        self.assertNotIn("private", err)
