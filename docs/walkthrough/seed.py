"""Shared synthetic seed; shell entrypoint requires the isolated walkthrough DB."""

from copy import deepcopy
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import uuid

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.utils import timezone

from apps.playtests.configuration import (
    apply_manifest,
    client_configuration,
    create_game,
    create_round,
    round_label,
    set_collection,
)
from apps.playtests.models import PlaytestDecision, PlaytestErasure, PlaytestProject, PlaytestRound, PlaytestRun
from playtest_lab.label import canonical_bytes


def write_label_examples(folder):
    """Refresh explicitly synthetic examples, including on a reused demo volume."""
    ids = json.loads((folder / "paths.json").read_text())
    round_ = PlaytestRound.objects.get(pk=ids["active"], is_test=True)
    label = round_label(round_)
    exported = {
        "format_version": 1,
        "configuration": client_configuration(round_),
        "history_omitted": 0,
        "batches": [json.loads((folder / "batch.json").read_text())],
    }
    (folder / "label.json").write_bytes(canonical_bytes(label))
    (folder / "export-pass.json").write_text(json.dumps(exported, indent=2) + "\n")
    bad = deepcopy(exported)
    event = next(item for item in bad["batches"][0]["events"] if item["type"] == "custom_event")
    event["data"]["name"] = "session_probe"
    (folder / "export-undeclared-event.json").write_text(json.dumps(bad, indent=2) + "\n")


def seed(folder, *, operator_password):
    if PlaytestProject.objects.exists() or get_user_model().objects.exists():
        raise RuntimeError("Refusing to seed a nonempty database; create a new temporary directory.")

    operator = get_user_model().objects.create_superuser("synthetic-operator", "", operator_password)
    project = create_game("Signal Garden (synthetic)", studio_name="Fictional walkthrough studio")
    manifest = json.loads(Path("examples/signal-garden/playtest.spec.example.json").read_text())
    manifest["project_id"] = str(project.pk)
    manifest["build"]["id"] = str(uuid.uuid4())
    manifest["round"]["id"] = str(uuid.uuid4())
    manifest["round"]["label"] = "Synthetic observations"
    manifest["round"]["closes_at"] = (timezone.now() + timedelta(days=2)).isoformat()
    apply_manifest(project, manifest)
    round_ = PlaytestRound.objects.get(pk=manifest["round"]["id"])
    assert round_.is_test and round_.collection_paused
    paused = create_round(
        round_.build,
        label="Synthetic connection check (paused)",
        question=round_.question,
        closes_at=timezone.now() + timedelta(days=2),
        is_test=True,
    )

    template = json.loads(Path("contracts/playtests/standard-1/batch.json").read_text())
    template.update(collection_id=str(round_.collection_id), round_id=str(round_.pk), build_id=str(round_.build_id))
    for event, name in zip(template["events"][1:4], manifest["build"]["definition"]["checkpoints"], strict=True):
        event["data"]["name"] = name
    custom = deepcopy(template["events"][-1])
    custom.update(
        type="custom_event",
        data={"name": "relay_attempt", "properties": {"solved": True, "rotations": 3, "tool": "prism"}},
    )
    template["events"].insert(-1, custom)

    def batch(kind):
        data = deepcopy(template)
        for field in ("tester_id", "run_id", "session_id", "batch_id"):
            data[field] = str(uuid.uuid4())
        if kind == "partial":
            data["coverage"] = "partial"
            data["events"] = data["events"][2:]
            data["events"][0].update(type="capture_gap", data={"reason": "queue_full", "missing_events": 2})
        elif kind == "unfinished":
            data["events"] = data["events"][:2]
        for index, event in enumerate(data["events"], 1):
            event["event_id"] = str(uuid.uuid4())
            event["sequence"] = index if kind != "partial" else index + 2
            event["clock"]["elapsed_ms"] = event["clock"]["simulation_ms"] = index * 1000
        return data

    client = Client(HTTP_HOST="127.0.0.1")
    first = batch("complete")
    rejected = client.post("/api/playtests/v1/batches/", json.dumps(first), content_type="application/json")
    assert rejected.status_code == 503 and rejected.json() == {"error": "collection_paused"}, rejected.content
    assert not PlaytestRun.objects.exists()
    round_ = set_collection(round_, "open")
    for data in (first, batch("partial"), batch("unfinished")):
        response = client.post("/api/playtests/v1/batches/", json.dumps(data), content_type="application/json")
        assert response.status_code == 201, response.content

    reference = PlaytestRun.objects.get(client_id=first["run_id"])
    PlaytestDecision.objects.create(
        round=round_,
        created_by=operator,
        question=round_.question,
        evidence_summary="Synthetic example: two received relay_attempt events use the prism tool.",
        evidence_run=reference,
        limitations="Fabricated observations, three runs, partial coverage and a capture gap. No human behavior is established.",
        decision="Illustrative only: try a clearer prism cue in the next prototype.",
        follow_up_plan="In a future consented pilot, compare tool choices and ask players about the cue.",
    )

    # Exercise the real deletion path on a fourth synthetic tester, then verify retry rejection.
    erased = batch("complete")
    response = client.post("/api/playtests/v1/batches/", json.dumps(erased), content_type="application/json")
    assert response.status_code == 201, response.content
    call_command(
        "purge_playtest_telemetry",
        tester=uuid.UUID(erased["tester_id"]),
        reason="fabricated_data",
        operator=operator.username,
        apply=True,
        stdout=io.StringIO(),
    )
    response = client.post("/api/playtests/v1/batches/", json.dumps(erased), content_type="application/json")
    assert response.status_code == 410 and response.json() == {"error": "tester_erased"}, response.content
    call_command("purge_playtests", apply=True, stdout=io.StringIO())
    assert PlaytestRun.objects.count() == 3 and PlaytestErasure.objects.count() == 1
    assert not PlaytestRound.objects.filter(is_test=False).exists()
    assert PlaytestRun.objects.filter(coverage="partial").exists()

    metadata = {
        "project": str(project.pk),
        "build": str(round_.build_id),
        "active": str(round_.pk),
        "paused": str(paused.pk),
    }
    (folder / "paths.json").write_text(json.dumps(metadata))
    (folder / "batch.json").write_text(json.dumps(batch("complete")))
    write_label_examples(folder)
    print("Synthetic walkthrough ready: 3 retained runs, 1 erased tester; paused and erased uploads rejected.")


if __name__ in ("__main__", "django.core.management.commands.shell"):
    folder = Path(os.environ["WALKTHROUGH_DIR"]).resolve()
    if Path(connection.settings_dict["NAME"]).resolve() != folder / "db.sqlite3":
        raise RuntimeError("Use only the isolated WALKTHROUGH_DIR database.")
    seed(folder, operator_password="synthetic-local-only")
