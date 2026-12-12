"""Send one new synthetic run over the real HTTP API (no Django or Unity)."""

import json
from pathlib import Path
import urllib.request
import uuid


def send():
    batch = json.loads(Path("/demo-state/batch.json").read_text())
    for field in ("tester_id", "run_id", "session_id", "batch_id"):
        batch[field] = str(uuid.uuid4())
    for event in batch["events"]:
        event["event_id"] = str(uuid.uuid4())
    request = urllib.request.Request(
        "http://127.0.0.1:8000/api/playtests/v1/batches/",
        data=json.dumps(batch).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 201, response.status
        print(f"DEMO — synthetic run accepted: {batch['run_id']}")
        print(response.read().decode())
    print(
        f"Refresh http://127.0.0.1:8000/playtests/review/projects/{json.loads(Path('/demo-state/paths.json').read_text())['project']}/rounds/{batch['round_id']}/"
    )
    return batch


if __name__ == "__main__":
    send()
