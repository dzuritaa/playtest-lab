"""Synthetic local-only setup. Requires explicit isolated CI database.

DJANGO_SETTINGS_MODULE=config.settings.ci PLAYTESTS_LOCAL_PROBE=1 ...
python contracts/playtests/evidence/phase-6/seed_probe.py --output /tmp/fixture.json
Use --edge to add quota-sized rows after the normal-load run.
"""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import uuid

import django

django.setup()
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from apps.alumni.models import Project, Studio
from apps.core.models import MaintenanceHeartbeat
from apps.playtests.ingestion import canonical, six_months_after
from apps.playtests.models import (PlaytestBuild, PlaytestBudget, PlaytestEvent, PlaytestMembership,
                                  PlaytestProject, PlaytestRound, PlaytestRun, PlaytestSession, PlaytestTester)


def guard():
    database = connection.settings_dict
    if (os.environ.get("PLAYTESTS_LOCAL_PROBE") != "1" or settings.SETTINGS_MODULE != "config.settings.ci"
            or database["HOST"] not in ("127.0.0.1", "gtc-playtest-e6-db") or not database["NAME"].startswith("e6")):
        raise SystemExit("Refusing fixture writes outside the explicitly isolated E6 CI database.")


def game_event(sequence, event_id=None):
    elapsed = (sequence - 1) * 1000 if sequence > 2 else 0
    data = {"reason": "periodic"}
    kind, phase = "time_checkpoint", "playing"
    if sequence == 1:
        kind, phase = "run_started", "placing"
        data = {"difficulty": "normal", "seed": "e6-synthetic", "ruleset": "alignment-1"}
    elif sequence == 2:
        kind, phase, data = "session_started", "placing", {"mode": "new"}
    elif sequence == 3:
        kind, data = "starting_region_selected", {"region": "africa"}
    return {"event_id": event_id or str(uuid.uuid4()), "sequence": sequence, "type": kind, "phase": phase, "game_month": 0,
            "clock": {"elapsed_ms": elapsed, "simulation_ms": 0, "planning_ms": elapsed, "background_ms": 0, "excluded_ms": 0}, "data": data}


def packet(fixture, run_id, session_id, tester_id, start, count=32):
    return {"schema_version": "1.0", "adapter": "awakening-1", "collection_id": fixture["collection_id"],
            "build_id": fixture["build_id"], "round_id": fixture["round_id"], "tester_id": tester_id,
            "run_id": run_id, "session_id": session_id, "batch_id": str(uuid.uuid4()), "participation_version": "playtests-v1",
            "coverage": "from_start", "events": [game_event(sequence) for sequence in range(start, start + count)]}


def main(output, edge):
    guard()
    if edge:
        fixture = json.loads(Path(output).read_text())
        lab = PlaytestProject.objects.get(pk=fixture["project_id"])
        build = PlaytestBuild.objects.create(project=lab, label="Quota stress", source_revision="e6-synthetic-edge")
        round_ = PlaytestRound.objects.create(build=build, label="Quota stress", question="Synthetic capacity only", collection_paused=False, closes_at=timezone.now() + timedelta(days=1))
        round_.open()
        # A separate project prevents the normal pilot rows consuming its cap.
        game = Project.objects.create(studio=lab.project.studio, title="Quota synthetic", slug="e6-quota")
        project = PlaytestProject.objects.create(project=game, is_enabled=True)
        build2 = PlaytestBuild.objects.create(project=project, label="Quota synthetic", source_revision="e6-quota")
        target = PlaytestRound.objects.create(build=build2, label="Quota synthetic", question="Synthetic capacity only", collection_paused=False, closes_at=timezone.now() + timedelta(days=1))
        target.open()
        PlaytestMembership.objects.create(project=project, user=get_user_model().objects.get(username="e6-reader"))
        encoded_bytes = 0
        for number in range(25):
            tester = PlaytestTester.objects.create(round=target, client_id=uuid.uuid4())
            first_received = timezone.now()
            run = PlaytestRun.objects.create(project=project, round=target, tester=tester, client_id=uuid.uuid4(), coverage="from_start", first_received_at=first_received, expires_at=six_months_after(first_received))
            session = PlaytestSession.objects.create(run=run, client_id=uuid.uuid4())
            count = 19968 if number == 24 else 20000
            for begin in range(1, count + 1, 2000):
                rows = []
                for sequence in range(begin, min(count + 1, begin + 2000)):
                    event = game_event(sequence)
                    size = len(canonical(event))
                    encoded_bytes += size
                    rows.append(PlaytestEvent(run=run, session=session, client_id=event["event_id"], sequence=sequence,
                                payload=event, size_bytes=size, content_hash=__import__("hashlib").sha256(canonical({"session_id": str(session.client_id), "event": event})).hexdigest()))
                PlaytestEvent.objects.bulk_create(rows, batch_size=2000)
            if number == 24:
                ids = {"run_id": str(run.client_id), "session_id": str(session.client_id), "tester_id": str(tester.client_id)}
        PlaytestBudget.objects.create(project=project, retained_events=499968, retained_bytes=encoded_bytes)
        fixture["edge"] = {"project_id": str(project.pk), "round_id": str(target.pk), "build_id": str(build2.pk), "collection_id": str(target.collection_id),
                           "review_url": reverse("playtests:review_round", args=[project.pk, target.pk]), **ids, "seed_events": 499968}
    else:
        if PlaytestProject.objects.exists():
            raise SystemExit("Fixture database must be empty of playtest projects.")
        owner = get_user_model().objects.create_user("e6-reader", "e6@example.invalid")
        studio = Studio.objects.create(name="Synthetic E6", slug="e6-synthetic", owner=owner)
        game = Project.objects.create(studio=studio, title="Synthetic E6", slug="e6-synthetic")
        lab = PlaytestProject.objects.create(project=game, is_enabled=True)
        PlaytestMembership.objects.create(project=lab, user=owner)
        build = PlaytestBuild.objects.create(id="10000000-0000-4000-8000-000000000002", project=lab, label="Synthetic E6", source_revision="e6-local")
        round_ = PlaytestRound.objects.create(id="10000000-0000-4000-8000-000000000003", collection_id="10000000-0000-4000-8000-000000000001", build=build, label="Synthetic E6", question="Synthetic load", browser_origin="https://127.0.0.1:58485", collection_paused=False, closes_at=timezone.now() + timedelta(days=1))
        round_.open()
        client = Client(); client.force_login(owner)
        fixture = {"project_id": str(lab.pk), "round_id": str(round_.pk), "build_id": str(build.pk), "collection_id": str(round_.collection_id),
                   "review_url": reverse("playtests:review_round", args=[lab.pk, round_.pk]), "login_url": reverse("account_login"),
                   "cookie_name": settings.SESSION_COOKIE_NAME, "session_cookie": client.cookies[settings.SESSION_COOKIE_NAME].value}
        MaintenanceHeartbeat.objects.create(name="run_maintenance", last_run_at=timezone.now(), last_success_at=timezone.now())
        call_command("purge_playtests", apply=True)
    Path(output).write_text(json.dumps(fixture))
    print("Synthetic setup complete; session/identifiers not printed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--edge", action="store_true")
    args = parser.parse_args()
    main(args.output, args.edge)
