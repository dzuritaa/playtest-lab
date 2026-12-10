"""Replay synthetic streams emitted by the actual Godot command hooks.

Regenerate from the neighboring game checkout's test_playtest.gd using
GTC_E4_TRACE_OUTPUT. These are test fixtures, never participant data.
"""

from datetime import timedelta
import json
from pathlib import Path

from django.test import override_settings
from django.utils import timezone

from .contract import validate_bytes
from .models import PlaytestComment, PlaytestEvent, PlaytestReceipt, PlaytestRun
from .tests import LabFixture

STREAMS = Path(__file__).resolve().parents[2] / "contracts/playtests/evidence/phase-4/awakening-streams.json"


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class AwakeningAdapterTests(LabFixture):
    def test_actual_command_streams_preserve_choices_costs_endings_and_retry_receipts(self):
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.collection_paused = False
        self.round.save()
        self.round.open()
        total_events = 0
        total_batches = 0
        for trace in json.loads(STREAMS.read_text()):
            with self.subTest(trace=trace["trace"]):
                first_receipt = None
                first_payload = None
                # The first generated job carries a terminal comment. Filling
                # earlier batches later must reconcile the whole event stream.
                for body in trace["batches"]:
                    body.update(
                        collection_id=str(self.round.collection_id),
                        build_id=str(self.build.pk),
                        round_id=str(self.round.pk),
                    )
                    raw = json.dumps(body, ensure_ascii=False).encode()
                    validate_bytes(raw)
                    response = self.client.post("/api/playtests/v1/batches/", raw, content_type="application/json")
                    self.assertEqual(response.status_code, 201, response.content)
                    if first_receipt is None:
                        first_receipt, first_payload = response.json(), raw
                    total_batches += 1
                retry = self.client.post("/api/playtests/v1/batches/", first_payload, content_type="application/json")
                self.assertEqual(retry.status_code, 200)
                self.assertEqual(retry.json(), first_receipt)
                run = PlaytestRun.objects.get(client_id=body["run_id"])
                self.assertFalse(run.has_gaps)
                events = list(run.events.order_by("sequence").values_list("payload", flat=True))
                self.assertEqual([event["sequence"] for event in events], list(range(1, len(events) + 1)))
                self.assertEqual(events[0]["type"], "run_started")
                self.assertEqual(events[-1]["type"], "run_finished")
                self.assertEqual(events[-1]["data"]["outcome"], trace["outcome"])
                self.assertEqual(sum(event["type"] == "starting_region_selected" for event in events), 1)
                actual_costs = {
                    key: sum(event["data"].get("spent", {}).get(key, 0) for event in events)
                    for key in trace["expected_costs"]
                }
                for key, expected in trace["expected_costs"].items():
                    self.assertAlmostEqual(actual_costs[key], expected)
                self.assertEqual(run.comments.count(), 1)
                total_events += len(events)
        self.assertEqual(PlaytestEvent.objects.count(), total_events)
        self.assertEqual(PlaytestReceipt.objects.count(), total_batches)
        self.assertEqual(PlaytestComment.objects.count(), 3)
