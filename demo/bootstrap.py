"""Generate disposable credentials once per demo volume, never in the checkout."""

import json
import os
from pathlib import Path
import secrets

folder = Path("/demo-state")
folder.chmod(0o700)
os.chown(folder, 10001, 10001)
credentials = folder / "credentials.json"
if not credentials.exists():
    credentials.write_text(json.dumps({key: secrets.token_hex(32) for key in ("django", "postgres", "operator")}))
    credentials.chmod(0o600)
    os.chown(credentials, 10001, 10001)
password = folder / "postgres-password"
password.write_text(json.loads(credentials.read_text())["postgres"])
password.chmod(0o600)
os.chown(password, 10001, 10001)
print("DEMO — synthetic data. Disposable credentials stored in the demo volume.")
