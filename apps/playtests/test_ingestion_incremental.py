"""Incremental ingestion: same stored results as a full replay, bounded per-batch work."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from io import StringIO
import json
from pathlib import Path
import random
from types import ModuleType
from typing import Any
from unittest.mock import patch
import uuid

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from . import ingestion
from .adapters import ADAPTERS
from .adapters.state import StateMismatch, decode, encode
from .contract import LIMITS, compact
from .errors import ContractViolation
from .ingestion import load_batch, receive_batch
from .models import PlaytestBudget, PlaytestEvent, PlaytestRun, PlaytestRunState
from .policy import limits
from .replay import replay, replay_run, stored_items
from .summaries import pending_rebuild, rebuild
from .tests import LabFixture, create_build, standard_batch, standard_event

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts/playtests"


def _resumed_standard_stream():
    """Multi-session 45-event standard-1 stream with checkpoints, custom events, and completion."""
    session1 = "00000000-0000-4000-8000-000000000101"
    session2 = "00000000-0000-4000-8000-000000000102"
    first_events = [standard_event(1, "run_started", ms=0)]
    checkpoints = ["intro", "movement", "finish"]
    kinds = ["scout", "build", "ritual"]
    for seq in range(2, 23):
        if seq % 2 == 0:
            first_events.append(
                standard_event(seq, "checkpoint", ms=(seq - 1) * 500, data={"name": checkpoints[seq % 3]})
            )
        else:
            first_events.append(
                standard_event(
                    seq,
                    "custom_event",
                    ms=(seq - 1) * 500,
                    data={"name": "action", "properties": {"kind": kinds[seq % 3], "cost": seq * 10}},
                )
            )
    second_events = [standard_event(23, "session_started", ms=0, data={"mode": "resume"})]
    for seq in range(24, 45):
        ms = (seq - 23) * 400
        if seq % 2 == 0:
            second_events.append(standard_event(seq, "checkpoint", ms=ms, data={"name": checkpoints[seq % 3]}))
        else:
            second_events.append(
                standard_event(
                    seq,
                    "custom_event",
                    ms=ms,
                    data={"name": "action", "properties": {"kind": kinds[seq % 3], "cost": seq * 5}},
                )
            )
    second_events.append(standard_event(45, "run_finished", ms=9500, data={"outcome": "completed"}))
    base = standard_batch(session_id=session1, events=first_events)
    resumed = {**deepcopy(base), "session_id": session2, "batch_id": str(uuid.uuid4()), "events": second_events}
    return [base, resumed]


def _partial_standard_stream():
    """Partial-coverage standard-1 stream with a capture_gap and custom events."""
    events = [
        standard_event(3, "checkpoint", ms=2000, data={"name": "intro"}),
        standard_event(4, "capture_gap", ms=2500, data={"missing_events": 1, "reason": "queue_full"}),
        standard_event(
            5, "custom_event", ms=3000, data={"name": "action", "properties": {"kind": "scout", "cost": 15}}
        ),
        standard_event(6, "checkpoint", ms=4000, data={"name": "movement"}),
        standard_event(7, "run_finished", ms=5000, data={"outcome": "abandoned"}),
    ]
    return [standard_batch(coverage="partial", events=events)]


# Multi-batch runs covering published and synthetic standard-1 fixtures.
STREAMS: dict[str, tuple[str, Any]] = {
    "standard-1-complete": ("standard-1", ["standard-1/batch.json"]),
    "standard-1-resumed": ("standard-1", _resumed_standard_stream),
    "standard-1-partial": ("standard-1", _partial_standard_stream),
}


def load_stream(source):
    """Return (envelope, [(session_id, event)...]) for the first run found in the source."""
    if callable(source):
        batches = source()
    else:
        batches = []
        for name in source:
            value = json.loads((CONTRACTS / name).read_text())
            batches.extend(value if isinstance(value, list) else [value])
    run_id = batches[0]["run_id"]
    events = {}
    for batch in batches:
        if batch["run_id"] == run_id:
            for event in batch["events"]:
                events[event["sequence"]] = (batch["session_id"], event)
    envelope = {key: value for key, value in batches[0].items() if key not in ("events", "comment")}
    # Independent game exports can reuse the same deterministic run ID across rounds.
    envelope["run_id"] = str(uuid.uuid4())
    return envelope, [events[key] for key in sorted(events)]


def ruleset_of(adapter, events):
    for _, event in events:
        if event["type"] in ("run_started", "capture_started") and "ruleset" in event["data"]:
            return event["data"]["ruleset"]
    return ADAPTERS[adapter].rulesets[0]


def chunks(rng, events):
    """Split into per-session, sequence-contiguous batches of random size."""
    result: list[list[tuple[str, dict[str, Any]]]] = []
    current: list[tuple[str, dict[str, Any]]] = []
    size = rng.randint(1, 12)
    for item in events:
        if current and (item[0] != current[0][0] or len(current) >= size):
            result.append(current)
            current, size = [], rng.randint(1, 12)
        current.append(item)
    result.append(current)
    return result


def plan(rng, parts, mode):
    """Delivery order: in order, with late gap fills, or fully shuffled; retries mixed in."""
    order = list(range(len(parts)))
    if mode == "gaps":
        late = set(rng.sample(order, k=max(1, len(order) // 3)))
        order = [index for index in order if index not in late] + sorted(late, reverse=True)
    elif mode == "shuffled":
        rng.shuffle(order)
    deliveries, sent = [], []
    for index in order:
        deliveries.append(("new", index))
        sent.append(index)
        roll = rng.random()
        if roll < 0.15:
            deliveries.append(("retry", len(deliveries) - 1))
        elif roll < 0.3:
            deliveries.append(("repeat", rng.choice(sent)))
    return deliveries


def as_stored(value):
    return json.loads(json.dumps(value))


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class IncrementalTestCase(LabFixture):
    def collection(self, adapter, ruleset):
        build = create_build(
            project=self.lab, label=f"{adapter} build", source_revision="test", adapter=adapter, ruleset=ruleset
        )
        round_ = type(self.round).objects.create(
            build=build,
            label=adapter,
            question="Same summary as a full replay?",
            is_test=True,
            collection_paused=False,
            closes_at=timezone.now() + timedelta(days=2),
        )
        round_.open()
        return round_

    def batch(self, envelope, round_, items, batch_id=None, validate=True):
        body = {
            **deepcopy(envelope),
            "collection_id": str(round_.collection_id),
            "build_id": str(round_.build_id),
            "round_id": str(round_.pk),
            "session_id": items[0][0],
            "batch_id": batch_id or str(uuid.uuid4()),
            "events": [deepcopy(event) for _, event in items],
        }
        return load_batch(compact(body)) if validate else body

    def assert_matches_full_replay(self, run):
        run.refresh_from_db()
        adapter = run.round.build.adapter
        has_gaps, summary, _ = replay(adapter, stored_items(run, LIMITS["max_sequence"]), run.coverage)
        self.assertEqual(run.summary, as_stored(summary))
        self.assertEqual(run.has_gaps, has_gaps)
        self.assertEqual(run.summary_version, ADAPTERS[adapter].summary_version)
        state = PlaytestRunState.objects.get(run=run)
        self.assertEqual(state.event_count, run.events.count())
        self.assertEqual(state.last_sequence, max(run.events.values_list("sequence", flat=True)))


class IncrementalEquivalenceTests(IncrementalTestCase):
    def test_random_batch_orders_store_the_full_replay_summary(self):
        for name, (adapter, files) in STREAMS.items():
            envelope, events = load_stream(files)
            for seed, mode in enumerate(("in_order", "gaps", "shuffled", "in_order", "shuffled")):
                with self.subTest(stream=name, mode=mode, seed=seed):
                    rng = random.Random(f"{name}:{seed}")
                    round_ = self.collection(adapter, ruleset_of(adapter, events))
                    run_envelope = {**envelope, "run_id": str(uuid.uuid4()), "tester_id": str(uuid.uuid4())}
                    parts = chunks(rng, events)
                    sent: list[dict[str, Any]] = []
                    with patch.object(ingestion, "stored_items", wraps=ingestion.stored_items) as loaded:
                        for kind, index in plan(rng, parts, mode):
                            if kind == "retry":
                                batch = sent[index]
                                expected_status = False
                            else:
                                batch = self.batch(run_envelope, round_, parts[index])
                                expected_status = True
                            sent.append(batch)
                            created = receive_batch(batch).created
                            self.assertEqual(created, expected_status)
                            self.assert_matches_full_replay(PlaytestRun.objects.get(round=round_))
                    run = PlaytestRun.objects.get(round=round_)
                    self.assertEqual(run.events.count(), len(events))
                    if mode == "in_order":
                        # Pure appends and repeats never read stored events back.
                        self.assertEqual(loaded.call_count, 0)

    def test_stale_or_unreadable_state_falls_back_to_full_replay(self):
        envelope, events = load_stream(STREAMS["standard-1-resumed"][1])
        round_ = self.collection("standard-1", "standard-1")
        receive_batch(self.batch(envelope, round_, events[:6]))
        run = PlaytestRun.objects.get(round=round_)
        for tamper in (
            {"version": "0:old"},
            {"stream": encode({"unexpected": 1})},
            {"summary": ["x", []]},
        ):
            with self.subTest(tamper=sorted(tamper)):
                PlaytestRunState.objects.filter(run=run).update(**tamper)
                start = run.events.count()
                with patch.object(ingestion, "stored_items", wraps=ingestion.stored_items) as loaded:
                    receive_batch(self.batch(envelope, round_, events[start : start + 5]))
                self.assertEqual(loaded.call_count, 1)
                self.assert_matches_full_replay(run)

    def test_rebuild_refreshes_state_and_next_batch_resumes_it(self):
        envelope, events = load_stream(STREAMS["standard-1-resumed"][1])
        round_ = self.collection("standard-1", "standard-1")
        receive_batch(self.batch(envelope, round_, events[:22]))
        run = PlaytestRun.objects.get(round=round_)
        self.assertEqual(rebuild(apply=True, force=True)["rebuilt"], 1)
        self.assertTrue(PlaytestRunState.objects.filter(run=run).exists())
        receive_batch(self.batch(envelope, round_, events[22:32]))
        self.assert_matches_full_replay(run)

    def test_rebuild_command_upgrades_legacy_label_summaries_without_force(self):
        runs = []
        for adapter, files in STREAMS.values():
            envelope, events = load_stream(files)
            round_ = self.collection(adapter, ruleset_of(adapter, events))
            receive_batch(self.batch(envelope, round_, events[:5]))
            run = PlaytestRun.objects.get(round=round_)
            prefix, number = ADAPTERS[adapter].summary_version.rsplit(":", 1)
            old_version = f"{prefix}:{int(number) - 1}"
            PlaytestRun.objects.filter(pk=run.pk).update(
                summary={**run.summary, "reason_label": "Victoria"}, summary_version=old_version
            )
            PlaytestRunState.objects.filter(run=run).update(version=f"1:{adapter}:1:{old_version}")
            runs.append(run)
        output = StringIO()
        call_command("rebuild_playtest_summaries", "--apply", stdout=output)
        self.assertEqual(json.loads(output.getvalue())["rebuilt"], len(runs))
        self.assertEqual(PlaytestRunState.objects.count(), len(runs))
        for run in runs:
            run.refresh_from_db()
            adapter = run.round.build.adapter
            _, summary, _ = replay(adapter, stored_items(run, LIMITS["max_sequence"]), run.coverage)
            self.assertEqual(run.summary_version, ADAPTERS[adapter].summary_version)
            self.assertEqual(run.summary, as_stored(summary))
            self.assertNotIn("reason_label", run.summary)

    def test_adapter_without_incremental_support_keeps_full_replay(self):
        envelope, events = load_stream(STREAMS["standard-1-resumed"][1])
        round_ = self.collection("standard-1", "standard-1")
        source = ADAPTERS["standard-1"].implementation
        module = ModuleType("full_replay_only_adapter")
        for name in ("SUMMARY_VERSION", "validate_batch", "validate_stream", "RunSummary", "summarize_cohort"):
            setattr(module, name, getattr(source, name))
        with patch.dict(ADAPTERS, {"standard-1": replace(ADAPTERS["standard-1"], module=module)}):
            self.assertIsNone(ADAPTERS["standard-1"].state_version)
            receive_batch(self.batch(envelope, round_, events[:10]))
            receive_batch(self.batch(envelope, round_, events[10:22]))
        run = PlaytestRun.objects.get(round=round_)
        self.assertFalse(PlaytestRunState.objects.exists())
        has_gaps, summary, state = replay("standard-1", stored_items(run, LIMITS["max_sequence"]), run.coverage)
        self.assertIsNotNone(state)
        self.assertEqual((run.summary, run.has_gaps), (as_stored(summary), has_gaps))

    def test_conflicts_and_quotas_are_unchanged_on_the_incremental_path(self):
        envelope, events = load_stream(STREAMS["standard-1-resumed"][1])
        round_ = self.collection("standard-1", "standard-1")
        receive_batch(self.batch(envelope, round_, events[:10]))
        # Sending a second run_started after sequence 10 is a run-wide conflict.
        duplicate_start = [(events[0][0], standard_event(11, "run_started", ms=9000))]
        with self.assertRaises(ContractViolation) as raised:
            receive_batch(self.batch(envelope, round_, duplicate_start))
        self.assertEqual((raised.exception.code, raised.exception.kind), ("duplicate_run_start", "conflict"))
        # A stored event repeated under another session is changed content, never overwritten.
        moved = [(str(uuid.uuid4()), event) for _, event in events[9:10]]
        with self.assertRaises(ingestion.IngestionError) as raised:
            receive_batch(self.batch(envelope, round_, moved))
        self.assertEqual(raised.exception.status, 409)
        with self.settings(PLAYTESTS_INGESTION_LIMITS={"max_sequence": 12}):
            with self.assertRaises(ingestion.IngestionError) as raised:
                receive_batch(self.batch(envelope, round_, events[10:13]))
        self.assertEqual(raised.exception.status, 429)
        run = PlaytestRun.objects.get(round=round_)
        self.assertEqual(run.events.count(), 10)
        self.assert_matches_full_replay(run)


class StateCodecTests(TestCase):
    def test_round_trip_keeps_container_types_and_rejects_unknown_tags(self):
        from collections import Counter

        value = {"a": {1, 2}, ("k", "v"): Counter({("x", "y"): 2}), "l": [(1, 2), None, 1.5], 3: "int-key"}
        self.assertEqual(decode(json.loads(json.dumps(encode(value)))), value)
        with self.assertRaises(StateMismatch):
            decode(["?", []])
        with self.assertRaises(TypeError):
            encode(object())


def long_run_events(count):
    """A valid standard-1 run with custom events up to max_sequence."""
    start = standard_batch()
    events = [
        standard_event(1, "run_started", ms=0),
        standard_event(2, "checkpoint", ms=100, data={"name": "intro"}),
        standard_event(3, "checkpoint", ms=200, data={"name": "movement"}),
    ]
    for sequence in range(4, count + 1):
        events.append(
            standard_event(
                sequence,
                "custom_event",
                ms=sequence * 100,
                data={"name": "speed", "properties": {"step": sequence % 2}},
            )
        )
    return start, events


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class LongRunBenchmarkTests(IncrementalTestCase):
    def test_per_batch_work_does_not_grow_with_run_length(self):
        size = LIMITS["max_events_per_batch"]
        total = LIMITS["max_sequence"]
        envelope, events = long_run_events(total)
        envelope = {key: value for key, value in envelope.items() if key != "events"}
        round_ = self.collection("standard-1", "standard-1")
        session = envelope["session_id"]
        parts = [[(session, event) for event in events[index : index + size]] for index in range(0, total, size)]

        def measured(part):
            batch = self.batch(envelope, round_, part)
            with (
                patch.object(ingestion, "stored_items", wraps=ingestion.stored_items) as loaded,
                CaptureQueriesContext(connection) as queries,
            ):
                receive_batch(batch)
            payload_reads = [
                q["sql"]
                for q in queries
                if q["sql"].startswith("SELECT") and "playtestevent" in q["sql"] and "payload" in q["sql"]
            ]
            return len(queries), loaded.call_count, payload_reads

        receive_batch(self.batch(envelope, round_, parts[0]))
        short = measured(parts[1])
        early = PlaytestRun.objects.get(round=round_)
        early_bytes = len(compact(early.summary))
        early_state_bytes = len(compact(PlaytestRunState.objects.get(run=early).summary))
        for part in parts[2:-1]:
            # Filler batches are slices of a schema-valid stream; skip re-checking the schema.
            receive_batch(self.batch(envelope, round_, part, validate=False))
        long = measured(parts[-1])
        run = PlaytestRun.objects.get(round=round_)
        self.assertEqual(run.events.count(), total)
        self.assertGreater(total, 19000)
        # Same number of statements at 128 and at ~19,900 stored events; nothing reloaded.
        self.assertEqual(short[0], long[0])
        self.assertEqual((short[1], long[1]), (0, 0))
        self.assertEqual((short[2], long[2]), ([], []))
        self.assertEqual(PlaytestBudget.objects.get(project=self.lab).retained_events, total)
        self.assertEqual(PlaytestEvent.objects.filter(run=run).count(), total)
        self.assert_matches_full_replay(run)

        state = PlaytestRunState.objects.get(run=run)
        self.assertLess(len(compact(run.summary)), 12000)
        self.assertLess(len(compact(state.summary)), 16000)
        self.assertLess(len(compact(run.summary)) - early_bytes, 100)
        self.assertLess(len(compact(state.summary)) - early_state_bytes, 100)
        self.assertEqual(run.summary["counts"]["custom_event:speed"], total - 3)
        self.client.force_login(self.reader)
        from django.urls import reverse

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse("playtests:run", args=[self.lab.pk, round_.pk, run.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["events"]), limits()["page_size"])
        self.assertLess(len(response.content), 100000)
        self.assertTrue(
            all(
                "LIMIT" in q["sql"] or "COUNT" in q["sql"]
                for q in queries
                if "SELECT" in q["sql"] and "playtestevent" in q["sql"]
            )
        )


class GapFillBoundTests(IncrementalTestCase):
    """O3-2: a gap fill on a long run never replays the stored run inside the request."""

    def long_run_with_gap(self, total, missing):
        envelope, events = long_run_events(total)
        envelope = {key: value for key, value in envelope.items() if key != "events"}
        session = envelope["session_id"]
        round_ = self.collection("standard-1", "standard-1")
        receive_batch(self.batch(envelope, round_, [(session, event) for event in events[:3]]))
        run = PlaytestRun.objects.get(round=round_)
        stored = run.sessions.get()
        gap = [event for event in events if event["sequence"] == missing]
        rest = [event for event in events[3:] if event["sequence"] != missing]
        PlaytestEvent.objects.bulk_create(
            (ingestion.event_row(run, stored, session, event) for event in rest), batch_size=2000
        )
        replay_run(run, "standard-1", stored_items(run, LIMITS["max_sequence"]))
        return envelope, round_, run, [(session, event) for event in gap]

    def test_twenty_thousand_event_gap_fill_defers_the_replay_to_rebuild(self):
        total = LIMITS["max_sequence"] - 1
        self.assertGreater(total, 9 * ingestion.MAX_INLINE_REPLAY_EVENTS)
        envelope, round_, run, gap = self.long_run_with_gap(total, missing=5000)
        run.refresh_from_db()
        self.assertTrue(run.has_gaps)
        with (
            patch.object(ingestion, "stored_items", wraps=ingestion.stored_items) as loaded,
            patch.object(ingestion, "replay", wraps=ingestion.replay) as replayed,
            CaptureQueriesContext(connection) as queries,
        ):
            accepted = receive_batch(self.batch(envelope, round_, gap))
            receipt, created = accepted.receipt, accepted.created
        self.assertTrue(created)
        self.assertEqual(receipt.accepted_events, 1)
        # Bounded: no stored payload is read and nothing is replayed in the request.
        self.assertEqual((loaded.call_count, replayed.call_count), (0, 0))
        payload_reads = [
            q["sql"]
            for q in queries
            if q["sql"].startswith("SELECT") and "playtestevent" in q["sql"] and "payload" in q["sql"]
        ]
        self.assertEqual(payload_reads, [])
        self.assertLess(len(queries), 40)
        run.refresh_from_db()
        self.assertEqual((run.summary, run.summary_version), ({}, ""))
        self.assertFalse(PlaytestRunState.objects.filter(run=run).exists())
        self.assertEqual(run.events.count(), total)
        self.assertEqual(pending_rebuild(), 1)

        # Later in-order batches of a pending run stay bounded too, until maintenance runs.
        extra = deepcopy(gap[0][1])
        extra.update(event_id=str(uuid.uuid4()), sequence=total + 1)
        extra["clock"] = {
            "elapsed_ms": (total + 1) * 100,
            "simulation_ms": (total + 1) * 100,
            "planning_ms": 0,
            "background_ms": 0,
            "excluded_ms": 0,
        }
        with patch.object(ingestion, "stored_items", wraps=ingestion.stored_items) as loaded:
            receive_batch(self.batch(envelope, round_, [(gap[0][0], extra)]))
        self.assertEqual(loaded.call_count, 0)
        self.assertEqual(pending_rebuild(), 1)

        self.client.force_login(self.reader)
        from django.urls import reverse

        response = self.client.get(reverse("playtests:run", args=[self.lab.pk, round_.pk, run.pk]))
        self.assertContains(response, "Summary rebuild pending")

        result = rebuild(apply=True)
        self.assertEqual((result["rebuilt"], result["failed"], result["remaining"]), (1, [], 0))
        self.assert_matches_full_replay(run)
        self.assertFalse(run.has_gaps)
        self.assertEqual(pending_rebuild(), 0)

    def test_small_runs_still_replay_gap_fills_inline(self):
        envelope, round_, run, gap = self.long_run_with_gap(200, missing=150)
        with patch.object(ingestion, "stored_items", wraps=ingestion.stored_items) as loaded:
            receive_batch(self.batch(envelope, round_, gap))
        self.assertEqual(loaded.call_count, 1)
        self.assert_matches_full_replay(run)
        self.assertFalse(run.has_gaps)
