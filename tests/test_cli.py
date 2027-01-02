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
from playtest_lab.manifest import new_manifest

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

    def test_doctor_falls_back_to_public_label_when_readyz_is_restricted(self):
        from email.message import Message
        from unittest.mock import MagicMock
        from urllib.error import HTTPError

        from playtest_lab.label import build_label

        label = build_label(
            self.config,
            operator_name="Example Operator",
            operator_contact=None,
            game_title="Example Game",
            studio_name="Example Studio",
            comments_stored=False,
            comment_limits={"max_comment_characters": 1000, "max_comments_per_run": 10},
        )
        label_bytes = json.dumps(label).encode()

        def http_error(code, detail="secret-proxy-body"):
            return HTTPError("https://playtests.example.invalid", code, detail, Message(), io.BytesIO(detail.encode()))

        def ok_response(payload):
            response = MagicMock()
            response.__enter__.return_value.read.return_value = payload
            return response

        for restricted in (403, 404):
            with self.subTest(restricted=restricted), patch("playtest_lab.cli.build_opener") as opener:
                opener.return_value.open.side_effect = [http_error(restricted), ok_response(label_bytes)]
                status, out, err = self.call("doctor", "--config", self.source)
                self.assertEqual((status, err), (0, ""))
                payload = json.loads(out)
                self.assertEqual(payload["scope"], "configuration_and_public_label")
                self.assertEqual(payload["readiness"], "restricted")
                self.assertEqual(opener.return_value.open.call_count, 2)
                self.assertTrue(
                    opener.return_value.open.call_args_list[1]
                    .args[0]
                    .full_url.endswith(f"/playtests/labels/{self.config['round_id']}/label.json")
                )

        with patch("playtest_lab.cli.build_opener") as opener:
            opener.return_value.open.side_effect = [http_error(403), http_error(404)]
            status, out, err = self.call("doctor", "--config", self.source)
            self.assertEqual((status, out), (3, ""))
            self.assertIn("readiness_restricted", json.loads(err)["error"])
            self.assertNotIn("secret-proxy-body", err)

            opener.return_value.open.side_effect = [http_error(404), http_error(404)]
            status, _, err = self.call("doctor", "--config", self.source)
            self.assertEqual(status, 3)
            self.assertIn("server_unreachable_or_not_ready", json.loads(err)["error"])

        for no_fallback in (503, 302):
            with self.subTest(no_fallback=no_fallback), patch("playtest_lab.cli.build_opener") as opener:
                opener.return_value.open.side_effect = [http_error(no_fallback), ok_response(label_bytes)]
                status, _, err = self.call("doctor", "--config", self.source)
                self.assertEqual(status, 3)
                self.assertEqual(opener.return_value.open.call_count, 1)
                self.assertIn("server_unreachable_or_not_ready", json.loads(err)["error"])

        wrong_label = deepcopy(label)
        wrong_label["round"]["round_id"] = "00000000-0000-4000-8000-000000000099"
        for bad_payload in (b"not-json", json.dumps(wrong_label).encode()):
            with self.subTest(bad_payload=bad_payload[:12]), patch("playtest_lab.cli.build_opener") as opener:
                opener.return_value.open.side_effect = [http_error(403), ok_response(bad_payload)]
                status, _, err = self.call("doctor", "--config", self.source)
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(err)["error"], "unexpected_readiness_response")

    def test_configuration_rejects_credentials_unknown_fields_and_insecure_remote_urls(self):
        for change in (
            {"label_status": "unknown"},
            {"token": "secret"},
            {"server_url": "http://example.invalid"},
            {"server_url": "https://user:password@example.invalid"},
        ):
            self.source.write_text(json.dumps({**self.config, **change}))
            status, out, err = self.call("doctor", "--config", self.source)
            self.assertEqual(status, 1)
            self.assertNotIn("password", err)

    def test_label_status_notices_for_draft_final_and_legacy_configs(self):
        def call_human(*args):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                result = main(list(map(str, args)))
            return result, out.getvalue(), err.getvalue()

        for label_status, expected_stderr in (
            (None, ""),
            ("draft", "DRAFT:"),
            ("final", "FINAL: the data label is frozen."),
        ):
            with self.subTest(label_status=label_status):
                cfg = deepcopy(self.config)
                if label_status is not None:
                    cfg["label_status"] = label_status
                source = self.folder / f"config-{label_status or 'legacy'}.json"
                source.write_text(json.dumps(cfg))
                dest = self.folder / f"out-{label_status or 'legacy'}.json"
                status, out, err = self.call("init", "--from", source, "--output", dest, "--dry-run")
                self.assertEqual((status, err), (0, ""))
                payload = json.loads(out)
                if label_status is None:
                    self.assertNotIn("label_status", payload)
                    self.assertNotIn("warning", payload)
                else:
                    self.assertEqual(payload["label_status"], label_status)
                    self.assertEqual("warning" in payload, label_status == "draft")
                status, _, human_err = call_human("init", "--from", source, "--output", dest, "--dry-run")
                self.assertEqual(status, 0)
                if expected_stderr:
                    self.assertIn(expected_stderr, human_err)
                else:
                    self.assertEqual(human_err, "")
                with patch("playtest_lab.cli.build_opener") as opener:
                    opener.return_value.open.return_value.__enter__.return_value.read.return_value = b'{"status":"ok"}'
                    status, out, err = self.call("doctor", "--config", source)
                    self.assertEqual((status, err), (0, ""))
                    doctor = json.loads(out)
                    self.assertEqual(doctor.get("label_status"), label_status)
                    self.assertEqual("warning" in doctor, label_status == "draft")
                    status, _, human_err = call_human("doctor", "--config", source)
                    self.assertEqual(status, 0)
                    if expected_stderr:
                        self.assertIn(expected_stderr, human_err)
                    else:
                        self.assertEqual(human_err, "")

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

    def test_manifest_init_schema_validation_and_structured_errors(self):
        destination = self.folder / "playtest.spec.json"
        status, _, err = self.call(
            "init",
            "--manifest",
            "--server-url",
            "https://example.invalid",
            "--project-id",
            "00000000-0000-4000-8000-000000000001",
            "--output",
            destination,
        )
        self.assertEqual(status, 0, err)
        self.assertEqual(self.call("validate", destination)[0], 0)
        status, output, _ = self.call("schema")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)["$id"], "urn:playtest-lab:manifest:1")
        document = json.loads(destination.read_text())
        self.assertIs(document["round"]["is_test"], True)
        self.assertIs(document["round"]["comments_enabled"], False)
        document["round"]["is_test"] = "false"
        destination.write_text(json.dumps(document))
        status, _, err = self.call("validate", destination)
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(err)["error"]["path"], "/round/is_test")

    def test_remote_client_never_follows_redirects_or_prints_response_secrets(self):
        from email.message import Message
        from urllib.error import HTTPError

        from playtest_lab.manifest import new_manifest
        from playtest_lab.remote_client import NoRedirect, RemoteError, request

        manifest = new_manifest("https://example.invalid", "00000000-0000-4000-8000-000000000001")
        token = self.folder / "agent.token"
        token.write_text("ptl_" + "a" * 43)
        with patch("playtest_lab.remote_client.build_opener") as opener:
            opener.return_value.open.side_effect = HTTPError(
                "https://example.invalid", 302, "sensitive", Message(), None
            )
            with self.assertRaisesRegex(RemoteError, "remote_request_failed") as error:
                request(manifest, "apply/", token_file=token, payload=manifest)
            self.assertNotIn("sensitive", str(error.exception))
            self.assertIsInstance(opener.call_args.args[0], NoRedirect)
        token.write_text("bad\nheader")
        with self.assertRaisesRegex(RemoteError, "token_file_invalid"):
            request(manifest, "report/", token_file=token)

    def test_remote_hints_cover_contract_and_preserve_json_without_echoing_server_text(self):
        from email.message import Message
        from urllib.error import HTTPError

        from playtest_lab.manifest import new_manifest
        from playtest_lab.remote_client import HINTS

        codes = json.loads((ROOT / "contracts/playtests/v1/errors.json").read_text())
        self.assertLessEqual(codes.keys(), HINTS.keys())
        self.assertIn("operator_required", HINTS)
        manifest = self.folder / "playtest.spec.json"
        manifest.write_text(json.dumps(new_manifest("https://example.invalid", "00000000-0000-4000-8000-000000000001")))
        token = self.folder / "agent.token"
        secret = "ptl_" + "a" * 43
        token.write_text(secret)
        args = ["apply", str(manifest), "--token-file", str(token)]

        def failure(status, error):
            body = io.BytesIO(json.dumps({"error": error}).encode())
            return HTTPError("https://example.invalid", status, secret, Message(), body)

        with patch("playtest_lab.remote_client.build_opener") as opener:
            opener.return_value.open.side_effect = [
                failure(422, {"code": "operator_contact_required", "path": "/" + secret, "message": secret}),
                failure(410, "tester_erased"),
                failure(409, {"code": "round_conflict", "path": "/round", "message": secret}),
                failure(503, {"code": [secret]}),
            ]
            for hint in ("PLAYTESTS_OPERATOR_CONTACT", "Stop retries"):
                with redirect_stderr(io.StringIO()) as diagnostic:
                    self.assertEqual(main(args), 1)
                self.assertIn(hint, diagnostic.getvalue())
                self.assertEqual(len(diagnostic.getvalue().splitlines()), 1)
                self.assertNotIn(secret, diagnostic.getvalue())
            status, out, err = self.call(*args)
            self.assertEqual((status, out), (1, ""))
            self.assertEqual(
                json.loads(err)["error"],
                {
                    "code": "round_conflict",
                    "path": "/round",
                    "retryable": False,
                    "message": "Check API access, configuration and server status.",
                },
            )
            status, _, err = self.call(*args)
            self.assertEqual(status, 3)
            self.assertNotIn(secret, err)
            self.assertEqual(json.loads(err)["error"]["code"], "remote_request_failed")

    def test_remote_distinguishes_http_5xx_from_transport_errors(self):
        from email.message import Message
        from urllib.error import HTTPError, URLError

        from playtest_lab.manifest import new_manifest
        from playtest_lab.remote_client import HINTS, RemoteError, request

        manifest = new_manifest("https://example.invalid", "00000000-0000-4000-8000-000000000001")
        token = self.folder / "agent.token"
        token.write_text("ptl_" + "a" * 43)

        for status_code in (500, 502, 504):
            with self.subTest(status_code=status_code), patch("playtest_lab.remote_client.build_opener") as opener:
                opener.return_value.open.side_effect = HTTPError(
                    "https://example.invalid",
                    status_code,
                    "internal-traceback",
                    Message(),
                    io.BytesIO(b"<html>502</html>"),
                )
                with self.assertRaises(RemoteError) as error:
                    request(manifest, "status/", token_file=token)
                self.assertTrue(error.exception.retryable)
                self.assertEqual(error.exception.code, "remote_request_failed")
                self.assertIn(HINTS["server_error"], str(error.exception))
                self.assertNotIn("internal-traceback", str(error.exception))
                self.assertNotIn("<html>", str(error.exception))

        for transport_exc in (URLError("dns-secret"), TimeoutError("timed out"), ConnectionError("reset")):
            with (
                self.subTest(exc=type(transport_exc).__name__),
                patch("playtest_lab.remote_client.build_opener") as opener,
            ):
                opener.return_value.open.side_effect = transport_exc
                with self.assertRaises(RemoteError) as error:
                    request(manifest, "status/", token_file=token)
                self.assertTrue(error.exception.retryable)
                self.assertEqual(error.exception.code, "server_unreachable")
                self.assertIn(HINTS["server_unreachable"], str(error.exception))
                self.assertNotIn("dns-secret", str(error.exception))

    def test_config_export_preserves_existing_file_and_supports_force(self):
        from playtest_lab.manifest import new_manifest

        manifest_path = self.folder / "playtest.spec.json"
        manifest = new_manifest("https://example.invalid", "00000000-0000-4000-8000-000000000001")
        manifest_path.write_text(json.dumps(manifest))
        token = self.folder / "agent.token"
        token.write_text("ptl_" + "a" * 43)
        output = self.folder / "playtest.json"
        output.write_text('{"keep": true}\n')
        round_id = self.config["round_id"]
        exported_cfg = {**self.config, "label_status": "final"}
        api_payload = json.dumps({"ok": True, "configuration": exported_cfg}).encode()

        with patch("playtest_lab.remote_client.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = api_payload
            status, out, err = self.call(
                "config",
                "export",
                round_id,
                "--manifest",
                manifest_path,
                "--token-file",
                token,
                "--output",
                output,
            )
            self.assertEqual((status, out), (1, ""))
            self.assertEqual(
                json.loads(err)["error"],
                "output_exists: pass --force or choose another --output; existing files are preserved",
            )
            self.assertEqual(json.loads(output.read_text()), {"keep": True})

            status, out, err = self.call(
                "config",
                "export",
                round_id,
                "--manifest",
                manifest_path,
                "--token-file",
                token,
                "--output",
                output,
                "--force",
            )
            self.assertEqual((status, err), (0, ""))
            self.assertEqual(json.loads(out)["output"], str(output))
            self.assertEqual(json.loads(output.read_text()), exported_cfg)

    def test_human_summaries_without_json_and_multi_engine_help(self):
        from playtest_lab.manifest import new_manifest

        def call_human(*args):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                result = main(list(map(str, args)))
            return result, out.getvalue(), err.getvalue()

        help_out = io.StringIO()
        with redirect_stdout(help_out), self.assertRaises(SystemExit) as exited:
            main(["--help"])
        self.assertEqual(exited.exception.code, 0)
        self.assertIn("Unity, Godot, or standard playtest", help_out.getvalue())

        # init
        init_out = self.folder / "human-playtest.json"
        status, out, err = call_human("init", "--from", self.source, "--output", init_out, "--dry-run")
        self.assertEqual((status, err), (0, ""))
        self.assertIn("Dry run: would write", out)
        status, out, err = call_human("init", "--from", self.source, "--output", init_out)
        self.assertEqual((status, err), (0, ""))
        self.assertIn("Wrote", out)

        # validate (batch and manifest)
        batch = self.folder / "batch.json"
        batch.write_text(json.dumps(self.batch))
        status, out, err = call_human("validate", batch, "--config", self.source)
        self.assertEqual((status, err), (0, ""))
        self.assertIn("Valid:", out)
        self.assertIn("nothing uploaded", out)

        manifest_path = self.folder / "playtest.spec.json"
        manifest = new_manifest("https://example.invalid", "00000000-0000-4000-8000-000000000001")
        manifest_path.write_text(json.dumps(manifest))
        status, out, err = call_human("validate", manifest_path)
        self.assertEqual((status, err), (0, ""))
        self.assertIn("Valid manifest", out)

        # apply, status, report, config
        token = self.folder / "agent.token"
        token.write_text("ptl_" + "a" * 43)
        round_id = self.config["round_id"]
        responses = [
            {
                "ok": True,
                "dry_run": False,
                "build": {"id": "b1", "action": "create"},
                "round": {"id": "r1", "action": "create_paused"},
            },
            {
                "ok": True,
                "round_id": round_id,
                "status": "open",
                "paused": False,
                "is_test": True,
                "accepts_collection": True,
                "collection_error": None,
                "runs": 3,
                "latest_received_at": "2026-01-01T00:00:00Z",
            },
            {
                "ok": True,
                "round_id": round_id,
                "is_test": True,
                "summary": {
                    "observed_runs": 3,
                    "complete_runs": 1,
                    "partial_runs": 1,
                    "runs_with_gaps": 1,
                    "checkpoints": [{"name": "intro", "runs": 2}],
                },
            },
            {"ok": True, "configuration": {**self.config, "label_status": "final"}},
        ]
        with patch("playtest_lab.remote_client.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.side_effect = [
                json.dumps(item).encode() for item in responses
            ]
            status, out, err = call_human("apply", manifest_path, "--token-file", token)
            self.assertEqual((status, err), (0, ""))
            self.assertIn("Applied: build b1 (create), round r1 (create_paused).", out)

            status, out, err = call_human("status", round_id, "--manifest", manifest_path, "--token-file", token)
            self.assertEqual((status, err), (0, ""))
            self.assertIn("accepting uploads; 3 runs", out)

            status, out, err = call_human("report", round_id, "--manifest", manifest_path, "--token-file", token)
            self.assertEqual((status, err), (0, ""))
            self.assertIn("3 observed (1 complete, 1 partial, 1 with gaps)", out)
            self.assertIn("intro=2", out)

            exported_path = self.folder / "exported.json"
            status, out, err = call_human(
                "config",
                "export",
                round_id,
                "--manifest",
                manifest_path,
                "--token-file",
                token,
                "--output",
                exported_path,
            )
            self.assertEqual(status, 0)
            self.assertIn("Exported configuration to", out)
            self.assertIn("FINAL: the data label is frozen.", err)

    def test_round_id_defaults_to_manifest_round_id(self):
        manifest_path = self.folder / "playtest.spec.json"
        manifest = new_manifest("https://playtests.example.invalid", self.config["collection_id"])
        manifest_round_id = manifest["round"]["id"]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        token = self.folder / "agent.token"
        token.write_text("ptl_" + "a" * 43)
        payload = {
            "ok": True,
            "round_id": manifest_round_id,
            "status": "open",
            "paused": False,
            "is_test": True,
            "accepts_collection": True,
            "collection_error": None,
            "runs": 1,
        }
        with patch("playtest_lab.remote_client.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(
                payload
            ).encode()
            status, out, err = self.call("status", "--manifest", manifest_path, "--token-file", token)
            self.assertEqual((status, err), (0, ""))
            self.assertEqual(json.loads(out)["round_id"], manifest_round_id)
            requested_url = opener.return_value.open.call_args.args[0].full_url
            self.assertIn(f"/rounds/{manifest_round_id}/status/", requested_url)
