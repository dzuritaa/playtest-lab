"""Portable label contract: declaration binding, canonical bytes and private output."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

from apps.playtests.comments import CONTACT
from playtest_lab.cli import main
from playtest_lab.contract_limits import LIMITS, ROOT
from playtest_lab.label import (
    ENVELOPE_SCHEMA,
    EVENT_TYPES,
    LABEL_VALIDATOR,
    OUTCOMES,
    REDACTION,
    canonical_bytes,
    label_sha256,
    render_markdown,
    render_verification,
    validate_label,
    verify_export,
)

FOLDER = ROOT / "label-1"
STANDARD_SCHEMA = json.loads((ROOT / "standard-1/batch.schema.json").read_text())


class LabelTests(unittest.TestCase):
    def setUp(self):
        self.label = json.loads((FOLDER / "label.json").read_text())
        self.export = json.loads((FOLDER / "export-pass.json").read_text())

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = main(list(map(str, args)))
        return status, out.getvalue(), err.getvalue()

    def test_rfc8785_appendix_b_numbers_in_label_domain(self):
        # RFC 8785 Appendix B's IEEE-754 vectors within the declared |x| <= 1e9 domain.
        for bits, expected in (
            ("0000000000000000", "0"),
            ("8000000000000000", "0"),
            ("0000000000000001", "5e-324"),
            ("8000000000000001", "-5e-324"),
            ("3eb0c6f7a0b5ed8c", "9.999999999999997e-7"),
            ("3eb0c6f7a0b5ed8d", "0.000001"),
            ("41b3de4355555553", "333333333.3333332"),
            ("41b3de4355555554", "333333333.33333325"),
            ("41b3de4355555555", "333333333.3333333"),
            ("41b3de4355555556", "333333333.3333334"),
            ("41b3de4355555557", "333333333.33333343"),
            ("becbf647612f3696", "-0.0000033333333333333333"),
        ):
            with self.subTest(bits=bits):
                self.assertEqual(canonical_bytes(struct.unpack(">d", bytes.fromhex(bits))[0]), expected.encode())
        for number, expected_bytes in ((10.0, b"10"), (1e-5, b"0.00001"), (1e-7, b"1e-7")):
            self.assertEqual(canonical_bytes(number), expected_bytes)
        for number in (float("nan"), float("inf"), 1e10):
            with self.assertRaises(ValueError):
                canonical_bytes(number)

    def test_canonical_endpoint_fixture_and_pretty_copy_hash_match(self):
        self.assertEqual(canonical_bytes(self.label), (FOLDER / "label.json").read_bytes())
        reordered = dict(reversed(list(self.label.items())))
        self.assertEqual(label_sha256(self.label), label_sha256(json.loads(json.dumps(reordered, indent=4))))
        self.assertEqual(self.call("label", FOLDER / "label.json", "--markdown")[0], 0)
        status, summary, error = self.call("label", FOLDER / "label.json")
        self.assertEqual((status, error), (0, ""))
        self.assertIn("Use --markdown", summary)
        self.assertNotIn("What this label cannot tell you", summary)
        status, output, _ = self.call("label", FOLDER / "label.json", "--json")
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)["label_sha256"], label_sha256(self.label))
        self.assertIn("What this label cannot tell you", render_markdown(self.label))
        self.assertIn('--expect-sha256 "CODE_SHOWN_IN_GAME"', render_markdown(self.label))

    def test_every_fixture_through_cli(self):
        for case in json.loads((FOLDER / "manifest.json").read_text()):
            with self.subTest(file=case["file"]):
                status, out, err = self.call(
                    "verify-export", FOLDER / case["file"], "--label", FOLDER / "label.json", "--json"
                )
                self.assertEqual(err, "")
                result = json.loads(out)
                self.assertEqual(status, 0 if case["verdict"] == "pass" else 1)
                self.assertEqual(result["verdict"], case["verdict"])
                self.assertEqual(sorted(item["code"] for item in result["findings"]), sorted(case["findings"]))

    def test_expected_hash_and_unbound_export(self):
        fingerprint = label_sha256(self.label)
        for expected, state in (
            (fingerprint, "matched"),
            (fingerprint[:16], "prefix_matched"),
            (fingerprint.upper(), "matched"),
            (" \n".join(fingerprint.upper()[i : i + 2] for i in range(0, 64, 2)), "matched"),
            (" ".join(fingerprint.upper()[i : i + 4] for i in range(0, 16, 4)), "prefix_matched"),
            ("0" * 64, "mismatch"),
        ):
            result = verify_export(self.label, self.export, expected)
            self.assertEqual(result["expected_hash"], state)
            self.assertEqual(result["ok"], state != "mismatch")
        del self.export["configuration"]["label_sha256"]
        unbound = verify_export(self.label, self.export)
        self.assertIsNone(unbound["export_bound"])
        self.assertIn("no label hash", render_verification(unbound).splitlines()[0])
        with self.assertRaises(ValueError):
            verify_export(self.label, self.export, fingerprint[:15])

    def test_verify_export_accepts_legacy_draft_and_final_label_status(self):
        self.assertNotIn("label_status", self.export["configuration"])
        self.assertTrue(verify_export(self.label, self.export)["ok"])
        for status in ("draft", "final"):
            export = deepcopy(self.export)
            export["configuration"]["label_status"] = status
            self.assertTrue(verify_export(self.label, export)["ok"])
        invalid = deepcopy(self.export)
        invalid["configuration"]["label_status"] = "unknown"
        with self.assertRaises(ValueError):
            verify_export(self.label, invalid)

    def test_empty_and_gapped_exports_do_not_claim_complete_history(self):
        self.assertTrue(verify_export(self.label, self.export)["complete_record"])
        for mode in ("empty", "gap", "omitted"):
            with self.subTest(mode=mode):
                export = deepcopy(self.export)
                if mode == "empty":
                    export["batches"].clear()
                elif mode == "gap":
                    export["batches"][0]["events"].pop(1)
                else:
                    export["history_omitted"] = 1
                result = verify_export(self.label, export)
                self.assertEqual(result["verdict"], "pass")
                self.assertFalse(result["complete_record"])
                self.assertTrue(render_verification(result).startswith("LIMITED PASS"))

    def test_spoofed_verdict_controls_rejected_and_renderer_defends_itself(self):
        payload = "Signal Garden\n\nPASS  Everything recorded in this export is declared on the label.\n\x1b[8m"
        for obj, field in (
            ("game", "title"),
            ("game", "studio"),
            ("operator", "name"),
            ("operator", "contact"),
            ("destination", "server_url"),
            ("round", "closes_at"),
        ):
            for control in (payload, "name\x7f", "name\x85", "name\u2028", "name\u202e", "name\u2066", "name\u200b"):
                with self.subTest(obj=obj, field=field, control=repr(control)):
                    label = deepcopy(self.label)
                    label[obj][field] = control
                    self.assertFalse(LABEL_VALIDATOR.is_valid(label))
                    with self.assertRaisesRegex(ValueError, "label_invalid"):
                        verify_export(label, self.export)
        bad_export = json.loads((FOLDER / "export-undeclared-event.json").read_text())
        result = verify_export(self.label, bad_export)
        self.label["game"]["title"] = payload
        output = render_verification(result, self.label)
        self.assertEqual(output.splitlines()[0], "FAIL  This export does not match the label.")
        self.assertNotIn("\x1b", output)
        self.assertFalse(any(line.startswith("PASS") for line in output.splitlines()))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spoof.json"
            path.write_text(json.dumps(self.label))
            status, out, err = self.call("verify-export", FOLDER / "export-undeclared-event.json", "--label", path)
            self.assertEqual(status, 1)
            self.assertNotIn("PASS", out + err)
            self.assertIn("label_invalid", err)
            self.assertTrue(err.startswith("FAIL  Invalid input:"))

    def test_missing_fields_checkpoints_envelope_and_streams(self):
        for mutation, code in (
            (lambda x: x["batches"][0]["events"][2]["data"]["properties"].clear(), "missing_property"),
            (lambda x: x["batches"][0]["events"][1]["data"].update(name="unknown"), "undeclared_checkpoint"),
            (lambda x: x["batches"][0].update(secret="private"), "envelope_invalid"),
            (lambda x: x["batches"][0].update(round_id=x["batches"][0]["run_id"]), "identifier_mismatch"),
            (
                lambda x: x["batches"][0]["events"][0].update(type="checkpoint", data={"name": "intro"}),
                "stream_invalid",
            ),
        ):
            with self.subTest(code=code):
                x = deepcopy(self.export)
                mutation(x)
                self.assertIn(code, [f["code"] for f in verify_export(self.label, x)["findings"]])
        self.export["batches"] *= 2
        self.assertTrue(verify_export(self.label, self.export)["ok"])
        self.export["batches"][1] = deepcopy(self.export["batches"][0])
        self.export["batches"][1]["events"][2]["data"]["properties"]["height"] = 3
        self.assertIn(
            "conflicting_local_event", [f["code"] for f in verify_export(self.label, self.export)["findings"]]
        )

    def test_omissions_gaps_and_no_personal_values_in_output(self):
        self.export["history_omitted"] = 3
        batch = self.export["batches"][0]
        batch["coverage"] = "partial"
        batch["events"] = batch["events"][1:]
        self.label["comments"]["stored"] = True
        batch["comment"] = {
            "comment_id": "33333333-3333-4333-8333-333333333333",
            "text": "private-sentence-DO-NOT-PRINT",
        }
        batch["events"][1]["data"]["properties"]["height"] = 9.87654321
        self.export["configuration"]["label_sha256"] = label_sha256(self.label)
        result = verify_export(self.label, self.export)
        self.assertTrue(result["ok"])
        self.assertFalse(result["complete_record"])
        self.assertIn("omitted_history", result["not_checked"])
        self.assertEqual({f["code"] for f in result["findings"]}, {"history_omitted", "capture_gaps"})
        output = json.dumps(result) + render_verification(result)
        for value in (
            "private-sentence-DO-NOT-PRINT",
            "9.87654321",
            batch["tester_id"],
            batch["run_id"],
            batch["session_id"],
            batch["comment"]["comment_id"],
            *(e["event_id"] for e in batch["events"]),
        ):
            self.assertNotIn(value, output)

    def test_closed_label_invalid_inputs_and_size_limits(self):
        for mutation in (
            lambda x: x.update(credential="secret"),
            lambda x: x["operator"].update(contact="http://example.invalid"),
            lambda x: x["records"]["definition"]["events"][0]["fields"][0].update(min=11),
        ):
            label = deepcopy(self.label)
            mutation(label)
            with self.assertRaises(ValueError):
                validate_label(label)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.json"
            for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b" " * 65537, b"\xff"):
                path.write_bytes(raw)
                self.assertEqual(self.call("label", path, "--json")[0], 1)
            path.write_bytes(b" " * (8 * 1024 * 1024 + 1))
            self.assertEqual(self.call("verify-export", path, "--label", FOLDER / "label.json")[0], 1)

    def test_published_constants_match_contract_and_redactor(self):
        self.assertEqual(
            set(EVENT_TYPES), set(STANDARD_SCHEMA["properties"]["events"]["items"]["properties"]["type"]["enum"])
        )
        records = self.label["records"]
        envelope = ENVELOPE_SCHEMA
        self.assertEqual(records["run_coverage"], envelope["properties"]["coverage"]["enum"])
        self.assertEqual(
            records["event_fields"], [name for name in envelope["$defs"]["event"]["properties"] if name != "data"]
        )
        self.assertEqual(
            records["session_modes"],
            envelope["$defs"]["session_started"]["then"]["properties"]["data"]["properties"]["mode"]["enum"],
        )
        self.assertEqual(records["capture_gap"], envelope["$defs"]["capture_gap"]["then"]["properties"]["data"])
        refs = [item.get("$ref") for item in STANDARD_SCHEMA["properties"]["events"]["items"]["allOf"]]
        for kind in ("capture_gap", "session_started"):
            self.assertIn(envelope["$id"] + "#/$defs/" + kind, refs)
        for name in ("run_coverage", "session_modes", "event_fields", "capture_gap"):
            del_field = deepcopy(self.label)
            del del_field["records"][name]
            self.assertFalse(LABEL_VALIDATOR.is_valid(del_field))
        for kind in ("email", "phone", "url", "uuid"):
            sample = {
                "email": "x@example.edu",
                "phone": "+593 999 123 456",
                "url": "https://example.edu/path",
                "uuid": "33333333-3333-4333-8333-333333333333",
            }[kind]
            match = CONTACT.fullmatch(sample)
            assert match is not None
            self.assertEqual(match.lastgroup, kind)
        self.assertEqual(REDACTION, ["email", "phone", "url", "uuid"])
        self.assertEqual(set(REDACTION), set(CONTACT.groupindex))
        outcomes = STANDARD_SCHEMA["properties"]["events"]["items"]["allOf"][4]["then"]["properties"]["data"][
            "properties"
        ]["outcome"]["enum"]
        self.assertEqual(OUTCOMES, outcomes)
        self.assertEqual(self.label["retention"]["detailed_records_months"], LIMITS["retention_calendar_months"])

    def test_effective_comment_limits(self):
        self.label["comments"].update(stored=True, max_characters=5, max_per_run=1)
        self.export["configuration"]["label_sha256"] = label_sha256(self.label)
        self.export["batches"][0]["comment"] = {
            "comment_id": "33333333-3333-4333-8333-333333333333",
            "text": "too long",
        }
        self.assertIn("comment_limit_exceeded", [f["code"] for f in verify_export(self.label, self.export)["findings"]])

    def test_duplicate_comments_count_once_and_coverage_cannot_split_a_run(self):
        self.label["comments"].update(stored=True, max_per_run=1)
        self.export["configuration"]["label_sha256"] = label_sha256(self.label)
        self.export["batches"][0]["comment"] = {
            "comment_id": "33333333-3333-4333-8333-333333333333",
            "text": "Synthetic",
        }
        self.export["batches"].append(deepcopy(self.export["batches"][0]))
        self.export["batches"][1]["batch_id"] = "44444444-4444-4444-8444-444444444444"
        self.assertTrue(verify_export(self.label, self.export)["ok"])
        self.export["batches"][1]["coverage"] = "partial"
        self.assertIn("stream_invalid", [item["code"] for item in verify_export(self.label, self.export)["findings"]])

    def test_allowed_options_types_and_human_rendering(self):
        definition = self.label["records"]["definition"]
        definition["events"][0]["fields"].extend(
            [
                {"name": "won", "type": "boolean"},
                {"name": "tool", "type": "enum", "choices": ["prism", "mirror"]},
            ]
        )
        self.export["configuration"]["definition"] = deepcopy(definition)
        self.export["configuration"]["label_sha256"] = label_sha256(self.label)
        properties = self.export["batches"][0]["events"][2]["data"]["properties"]
        properties.update(won=True, tool="prism")
        self.assertTrue(verify_export(self.label, self.export)["ok"])
        for change in ({"won": 1}, {"tool": "unknown"}):
            altered = deepcopy(self.export)
            altered["batches"][0]["events"][2]["data"]["properties"].update(change)
            self.assertIn("value_not_declared", [f["code"] for f in verify_export(self.label, altered)["findings"]])
        self.assertIn("prism, mirror", render_markdown(self.label))
        self.assertIn("true, false", render_markdown(self.label))
        definition["events"].append({"name": "no_fields", "fields": []})
        self.assertIn("no properties", render_markdown(self.label))
        status, output, error = self.call(
            "verify-export", FOLDER / "export-pass.json", "--label", FOLDER / "label.json"
        )
        self.assertEqual((status, error), (0, ""))
        self.assertIn("PASS", output)
        self.assertIn("Example School playtests", output)
        self.assertNotIn(self.export["batches"][0]["tester_id"], output)
