"""Expire and purge only the owned synthetic quota fixture, after load measurements."""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
from time import perf_counter

import django

django.setup()
from django.conf import settings
from django.db import connection
from django.utils import timezone
from apps.playtests.ingestion import six_months_after
from apps.playtests.models import PlaytestBudget, PlaytestEvent, PlaytestProject, PlaytestRun, PlaytestTester
from apps.playtests.retention import purge


def main(fixture, output):
    database = connection.settings_dict
    if (os.environ.get("PLAYTESTS_LOCAL_PROBE") != "1" or settings.SETTINGS_MODULE != "config.settings.ci"
            or database["HOST"] != "127.0.0.1" or database["NAME"] != "e6"):
        raise SystemExit("Only the explicitly isolated E6 quota fixture is allowed.")
    meta = json.loads(Path(fixture).read_text())["edge"]
    project = PlaytestProject.objects.get(pk=meta["project_id"], project__slug="e6-quota")
    runs = PlaytestRun.objects.filter(project=project)
    assert runs.count() == 25
    assert PlaytestEvent.objects.filter(run__project=project).count() == 500000
    budget = PlaytestBudget.objects.get(project=project)
    daily_before = [budget.quota_day.isoformat(), budget.daily_events, budget.daily_bytes]
    now = timezone.now()
    first = now - timedelta(days=220)
    # Explicitly advance only synthetic fixture history; never expose a clock flag in the operator CLI.
    runs.update(first_received_at=first, expires_at=six_months_after(first))
    project.builds.get(pk=meta["build_id"]).rounds.filter(pk=meta["round_id"]).update(collection_revoked_at=now)
    samples = []
    started = perf_counter()
    samples.append(purge(apply=True, limit=1))
    assert samples[0]["deleted_events"] == 20000
    assert not samples[0]["complete"] and samples[0]["expired_remaining"] == 24
    for _ in range(5):
        if samples[-1]["complete"]:
            break
        samples.append(purge(apply=True, limit=25))
    assert samples[-1]["complete"]
    assert not runs.exists()
    assert not PlaytestTester.objects.filter(round__build__project=project).exists()
    budget.refresh_from_db()
    assert budget.retained_events == budget.retained_bytes == 0
    assert daily_before == [budget.quota_day.isoformat(), budget.daily_events, budget.daily_bytes]
    result = {"scope": "owned synthetic quota project, expired after all HTTP measurements",
              "deleted_runs": sum(sample["deleted_runs"] for sample in samples),
              "deleted_events": sum(sample["deleted_events"] for sample in samples),
              "total_ms": round((perf_counter() - started) * 1000, 2),
              "first_20000_event_run_ms": samples[0]["duration_ms"],
              "partial_limit_resumed": True, "retained_budget_after": {"events": 0, "bytes": 0},
              "daily_unchanged": True, "jobs": samples}
    Path(output).write_text(json.dumps(result, indent=2))
    print("Quota purge passed: 25 runs / 500000 events; partial limit resumed; daily quota unchanged.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    main(args.fixture, args.output)
