"""Capture real local pages after demo/seed.py; optional tools are not server dependencies."""

import json
import os
from pathlib import Path

from PIL import Image  # type: ignore[import-not-found]
from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

folder = Path(os.environ["WALKTHROUGH_DIR"])
ids = json.loads((folder / "paths.json").read_text())
base = "http://127.0.0.1:18765"
output = Path("docs/walkthrough")
project = ids["project"]
setup = f"/playtests/setup/projects/{project}"
review = f"/playtests/review/projects/{project}/rounds/{ids['active']}/"

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
    page = browser.new_page(viewport={"width": 1120, "height": 960}, locale="en-US", color_scheme="light")

    def visit(path):
        response = page.goto(base + path)
        assert response.status == 200, (path, response.status)
        page.evaluate("document.fonts.ready")

    def capture(name, locator=None, *, full_page=True):
        path = output / f"{name}.png"
        if locator:
            page.locator(locator).screenshot(path=str(path))
        else:
            page.screenshot(path=str(path), full_page=full_page)
        with Image.open(path) as screenshot:
            screenshot.save(path, optimize=True)
        assert path.stat().st_size < 400_000, f"Keep walkthrough images small: {path}"
        print(f"{path}: {path.stat().st_size:,} bytes")

    visit("/accounts/login/")
    # Bootstrap the real session with CSRF intact. On plain HTTP, Chromium can send
    # Origin: null for a form with no-referrer; the server correctly rejects it.
    login = page.context.request.post(
        base + "/accounts/login/",
        form={
            "username": "synthetic-operator",
            "password": "synthetic-local-only",
            "csrfmiddlewaretoken": page.locator("input[name=csrfmiddlewaretoken]").input_value(),
        },
        headers={"Origin": base},
    )
    assert login.ok, login.status
    visit("/playtests/")
    assert "Signal Garden (synthetic)" in page.locator("body").inner_text()

    visit("/playtests/setup/games/new/")
    page.get_by_label("Or create a studio").fill("Fictional walkthrough studio")
    page.get_by_label("Game title").fill("Signal Garden (synthetic)")
    capture("01-game-setup")

    visit(f"{setup}/builds/new/")
    page.get_by_label("Build label").fill("Signal Garden prototype (synthetic)")
    page.get_by_label("Commit or export identifier").fill("signal-garden-1")
    page.get_by_label("Build changes").fill("Synthetic example only; not human playtests.")
    # The page pre-fills the saved Signal Garden checkpoints and typed event definition.
    capture("02-build-setup", full_page=False)

    visit(f"{setup}/builds/{ids['build']}/rounds/new/")
    page.get_by_label("Round label").fill("Relay integration check (synthetic)")
    page.get_by_label("Design question").fill("Which tool is used when repairing the relay?")
    page.get_by_label("Synthetic test round").check()
    capture("03-round-setup")

    for state in ("paused", "active"):
        visit(f"{setup}/rounds/{ids[state]}/")
        assert page.get_by_text("Synthetic test round. These observations are not human playtests.").is_visible()
        expected = "Paused" if state == "paused" else "Uploads enabled"
        assert expected in page.locator("body").inner_text()
        capture(f"04-round-{state}")

    visit(review)
    text = page.locator("#lab-round-content").inner_text()
    assert "Partial" in text and "with gaps" in text and "3 runs" in text
    capture("05-cohort", "#lab-round-content")
    capture("06-run-list", "#runs")
    capture("07-design-decision", "#decisions")

    visit("/playtests/operations/")
    status = json.loads(page.locator("body").inner_text())
    assert status["retention"]["problems"] == [] and status["stored"]["runs"] == 3
    # Chromium's built-in JSON viewer exposes its Pretty-print control by keyboard.
    page.keyboard.press("Tab")
    page.keyboard.press("Space")
    capture("08-retention-status")

    visit("/admin/playtests/playtestoperatorpurge/")
    assert "Fabricated or test data" in page.locator("body").inner_text()
    page.locator("#result_list tbody tr").first.get_by_role("link").first.click()
    page.wait_for_url("**/change/")
    capture("09-purge-audit")
    visit("/admin/playtests/playtesterasure/")
    assert "Fabricated or test data" in page.locator("body").inner_text()
    page.locator("#result_list tbody tr").first.get_by_role("link").first.click()
    page.wait_for_url("**/change/")
    capture("10-erasure-ledger")
    visit(f"/playtests/labels/{ids['active']}/")
    assert "What this label cannot tell you" in page.locator("body").inner_text()
    capture("11-data-label")
    browser.close()

assert sum(path.stat().st_size for path in output.glob("*.png")) < 1_900_000
