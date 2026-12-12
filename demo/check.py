"""End-to-end self-check against the running demo, also used by CI."""

from copy import deepcopy
import http.cookiejar
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid

import django
from django.conf import settings
from django.test import override_settings
from send_batch import send

django.setup()

from apps.playtests.models import PlaytestRound, PlaytestRun  # noqa: E402
from playtest_lab.label import canonical_bytes, label_sha256  # noqa: E402

base = "http://127.0.0.1:8000"
folder = Path("/demo-state")
metadata = json.loads((folder / "paths.json").read_text())
cookies = http.cookiejar.CookieJar()
browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies))


def request(path, data=None, *, headers=None, expected=200):
    req = urllib.request.Request(base + path, data=data, headers=headers or {})
    try:
        response = browser.open(req, timeout=10)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        body = response.read().decode()
        assert response.status == expected, (path, response.status, body)
        return body, response.headers


assert json.loads(request("/readyz/")[0])["status"] == "ok"
# The label is public and the synthetic exports run through the offline CLI.
label_path = f"/playtests/labels/{metadata['active']}/"
label_page, _ = request(label_path)
assert "What this label cannot tell you" in label_page
raw, headers = request(label_path + "label.json")
label = json.loads(raw)
assert raw.encode() == canonical_bytes(label)
assert headers["ETag"] == '"' + label_sha256(label) + '"'
assert headers["Cache-Control"] == "no-store" and headers["X-Robots-Tag"] == "noindex"
assert label == json.loads((folder / "label.json").read_text())
for filename, status, verdict in (("export-pass.json", 0, "pass"), ("export-undeclared-event.json", 1, "fail")):
    process = subprocess.run(
        [
            "python",
            "-m",
            "playtest_lab.cli",
            "verify-export",
            str(folder / filename),
            "--label",
            str(folder / "label.json"),
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert process.returncode == status, process.stderr
    result = json.loads(process.stdout)
    assert result["verdict"] == verdict and result["export_bound"] and not result["uploaded"]
    if status:
        assert [item["code"] for item in result["findings"]] == ["undeclared_custom_event"]

login, headers = request("/accounts/login/")
assert "DEMO — synthetic data" in login
assert headers["Referrer-Policy"] == "same-origin"
assert headers["X-Playtest-Lab-Demo"] == "synthetic-data-only"
assert not settings.DEBUG and not settings.PLAYTESTS_ALLOWED_ORIGINS
assert not settings.SECURE_SSL_REDIRECT and not settings.SESSION_COOKIE_SECURE
match = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', login)
assert match
csrf = match[1]
request("/accounts/login/", b"username=synthetic-operator", expected=403)
form = urllib.parse.urlencode(
    {"username": "synthetic-operator", "password": settings.DEMO_CREDENTIALS["operator"], "csrfmiddlewaretoken": csrf}
).encode()
page, _ = request("/accounts/login/", form, headers={"Origin": base})
assert "Signal Garden (synthetic)" in page and "DEMO — synthetic data" in page
assert any(cookie.name == "sessionid" for cookie in cookies)
assert all(not cookie.secure for cookie in cookies)
request("/playtests/setup/games/new/", b"title=should-not-exist", expected=403)
request("/admin/auth/user/add/", b"username=should-not-exist", expected=403)

template = json.loads((folder / "batch.json").read_text())


def post_batch(batch, expected):
    return request(
        "/api/playtests/v1/batches/",
        json.dumps(batch).encode(),
        headers={"Content-Type": "application/json"},
        expected=expected,
    )[0]


invalid_rounds: tuple[object, ...] = (str(uuid.uuid4()), [], None)
for invalid_round in invalid_rounds:
    invalid = deepcopy(template)
    invalid["round_id"] = invalid_round
    assert json.loads(post_batch(invalid, 403))["error"] == "demo_synthetic_only"

# Defense in depth: even the allowed round address cannot collect non-test data.
PlaytestRound.objects.filter(pk=metadata["active"]).update(is_test=False)
try:
    post_batch(template, 403)
finally:
    PlaytestRound.objects.filter(pk=metadata["active"]).update(is_test=True)

paused = PlaytestRound.objects.get(pk=metadata["paused"])
invalid = deepcopy(template)
invalid.update(round_id=str(paused.pk), collection_id=str(paused.collection_id))
assert json.loads(post_batch(invalid, 503))["error"] == "collection_paused"
request(
    "/api/playtests/v1/batches/",
    json.dumps(template).encode(),
    headers={"Content-Type": "application/json", "Origin": "https://example.com"},
    expected=403,
)
before = PlaytestRun.objects.count()
sent = send()
assert PlaytestRun.objects.count() == before + 1
assert PlaytestRun.objects.filter(client_id=sent["run_id"]).exists()
review, _ = request(f"/playtests/review/projects/{metadata['project']}/rounds/{metadata['active']}/")
assert f"{before + 1} runs" in review and "DEMO — synthetic data" in review

# Reusing the seed must refuse data, rather than overwriting an operator's DB.
spec = importlib.util.spec_from_file_location("walkthrough_seed", "/walkthrough_seed.py")
assert spec and spec.loader
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)
try:
    with override_settings(MIDDLEWARE=[m for m in settings.MIDDLEWARE if m != "demo_guard.DemoGuard"]):
        seed.seed(folder, operator_password="unused")
except RuntimeError as error:
    assert "nonempty" in str(error)
else:
    raise AssertionError("Seed accepted a nonempty database")

# Startup also checks every application table if there is no seed marker.
marker = folder / "paths.json"
saved_marker = marker.with_suffix(".held")
marker.rename(saved_marker)
try:
    startup = subprocess.run(["python", "/demo/start.py"], capture_output=True, text=True, timeout=20)
    assert startup.returncode != 0 and "Refusing to seed a nonempty DB" in startup.stderr
    assert not marker.exists()
finally:
    saved_marker.rename(marker)
assert PlaytestRun.objects.count() == before + 1
assert json.loads(request("/readyz/")[0])["status"] == "ok"
print(
    "Demo self-check passed: CSRF login, banner, read-only writes, synthetic-only ingestion, CORS, live run, public label, offline PASS/FAIL and seed refusal."
)
