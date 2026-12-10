"""Read-only audit of the synthetic E6 load; never print fixture identifiers."""
import argparse
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path

import django

django.setup()
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from apps.playtests.models import PlaytestEvent, PlaytestRun
from apps.playtests.operations import snapshot
from apps.playtests.retention import reconcile


def main(fixture, output):
    database = connection.settings_dict
    if (os.environ.get("PLAYTESTS_LOCAL_PROBE") != "1" or settings.SETTINGS_MODULE != "config.settings.ci"
            or database["HOST"] != "127.0.0.1" or database["NAME"] != "e6"):
        raise SystemExit("Only the explicitly isolated E6 database is allowed.")
    meta = json.loads(Path(fixture).read_text())
    normal = PlaytestRun.objects.filter(client_id__in=meta["load_run_ids"])
    edge = PlaytestRun.objects.filter(project_id=meta["edge"]["project_id"])
    assert normal.count() == 9
    assert PlaytestEvent.objects.filter(run__in=normal).count() == 864
    assert edge.count() == 25
    assert PlaytestEvent.objects.filter(run__in=edge).count() == 500000
    ledgers = [reconcile(project) for project in (meta["project_id"], meta["edge"]["project_id"])]
    assert all(row["before"] == row["expected"] for row in ledgers)
    with CaptureQueriesContext(connection) as queries:
        with redirect_stdout(io.StringIO()):
            call_command("playtest_status", check=True)
            call_command("purge_playtests")
    assert not any(query["sql"].lstrip().split()[0].upper() in {"INSERT", "UPDATE", "DELETE"} for query in queries)
    state = snapshot()
    result = {"normal_latest_runs": normal.count(), "normal_latest_events": 864,
              "edge_runs": edge.count(), "edge_events": 500000,
              "reconciled_project_ledgers": ledgers, "status_and_default_purge_write_queries": 0,
              "retention_check": "pass", "global_status": state,
              "fixture_scope": "all synthetic; includes previous local SDK/load experiments"}
    from django.core.serializers.json import DjangoJSONEncoder
    Path(output).write_text(json.dumps(result, cls=DjangoJSONEncoder, indent=2))
    print("E6 audit passed: 9/864 normal; 25/500000 edge; exact retained ledgers; read-only diagnostics.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    main(args.fixture, args.output)
