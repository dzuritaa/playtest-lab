# See Playtest Lab in 2 minutes

These are screenshots of the real local server, using **synthetic data only**. [Signal Garden](../examples/signal-garden/README.md) is a fictional puzzle, not a published game or an external pilot. Every tester label, identifier, observation, and design decision below was generated for this walkthrough. The setup forms are filled examples, not submissions; the saved build and rounds are created through the same configuration functions used by the panel and API.

## 1. Define the question and observations

The operator creates a game, saves a build's checkpoints and typed events, and creates a separate synthetic round. Build definitions stay fixed so later changes cannot rewrite old observations.

<details>
<summary>Game and build setup — synthetic example</summary>

![Real game setup form with a fictional studio and synthetic Signal Garden title.](walkthrough/01-game-setup.png)

*Synthetic game setup: no real studio or player account appears.*

![Real build setup form containing Signal Garden checkpoints and synthetic build notes.](walkthrough/02-build-setup.png)

*Synthetic build setup: the viewport shows the saved example's checkpoint names; typed custom event fields continue below it.*

</details>

![Real round setup form, with Synthetic test round selected.](walkthrough/03-round-setup.png)

*Synthetic round setup: the question is “Which tool is used when repairing the relay?”*

## 2. Keep collection paused until ready

New rounds start paused. Enabling server collection alone does not open a round or supply player consent. These are two separate synthetic rounds on the same build: an untouched connection check and an opened observation round.

![Real connection page for the paused synthetic round, with no uploads received.](walkthrough/04-round-paused.png)

*Synthetic paused round: the seed also verifies that attempting an upload returns `503 collection_paused` and stores no run.*

<details>
<summary>Active collection — synthetic round</summary>

![Real connection page for the active synthetic round, with a received upload.](walkthrough/04-round-active.png)

*Synthetic active round: uploads are enabled and a reference run is available. This is an operator control, not a consent screen.*

</details>

The tutorial sample shows this text before anything is sent (quoted from [the source](../packages/unity/Samples~/Tutorial/TutorialPlaytest.cs), not a screenshot):

> Optional telemetry: this example records tutorial checkpoints and an explicit ending, with random IDs for this round. No player name, account, email or device ID is requested. You can play without sharing, stop collection and clear local records, or export your record.
>
> **[Share this playtest]** · **[Play without sharing]**
>
> After sharing: **[Stop sharing and clear local records]** · **[Export my local record]**

The Unity consent screen was **not rendered or captured** for this walkthrough. The [Unity package guide](../packages/unity/README.md) and [tutorial source](../packages/unity/Samples~/Tutorial/TutorialPlaytest.cs) show the actual explanation, “Share this playtest,” “Play without sharing,” stop-and-clear, and local export controls. Integrators must adapt the explanation to their game. The sample offers a private deletion ID before declining on return and after stopping. Stopping the client clears its queue and local records; it does not delete data already on the server or files exported separately.

## 3. Read observations with their limits

![Real run list for three synthetic runs, including Partial with gaps and a run without a confirmed ending.](walkthrough/06-run-list.png)

*Synthetic run list: one complete run, one partial run with a declared capture gap, and one observed segment with no ending. A received `completed` outcome can coexist with partial coverage.*

The three synthetic runs have **two starts, two endings and one complete recording**. One run has both partial coverage and a gap. The third has a start and no confirmed ending. The [coverage counts](standard-telemetry.md#reading-capture-coverage) overlap. The two `relay_attempt` observations tell us which tool was used, but we would need to ask players why they chose it.

Choose **Download aggregates only** to inspect the counts without per-run rows. Choose a tester in the run table and notice that only **Download per-run details** remains available. **View all** restores both [download options](standard-telemetry.md#downloading-round-results).

<details>
<summary>Full cohort summary, coverage and run table — synthetic data</summary>

![Real cohort summary for synthetic Signal Garden data, including checkpoint counts, declared properties, partial coverage and capture gaps.](walkthrough/05-cohort.png)

*Synthetic cohort: the real summary and run table retain the sample size and coverage limits. The decision below them is illustrative.*

</details>

## 4. Record a decision without copying telemetry

![Real design decision log with explicitly synthetic evidence, limitations, an illustrative decision, and a follow-up plan.](walkthrough/07-design-decision.png)

*Synthetic decision: try a clearer prism cue, then verify it in a future consented pilot. This example demonstrates the log; it is not a validated design finding or a commitment from a pilot partner.*

## 5. Check retention and erasure

Detailed runs expire six calendar months after first ingestion. The host must run scheduled purge and check its heartbeat. The operator diagnostic currently returns JSON, while Django Admin exposes the purge audit and hash-only erasure ledger.

<details>
<summary>Retention status (operator JSON) — synthetic data</summary>

![Actual operator JSON diagnostic in Chromium's Pretty-print viewer for the synthetic database.](walkthrough/08-retention-status.png)

*Synthetic retention status: a successful purge heartbeat (`heartbeat_age_seconds`), no retention problems (`retention.problems: []`), and 3 remaining runs (`stored.runs: 3`). This is a point-in-time check, not proof of six months of operation.*

</details>

![Real Django Admin purge audit for a fabricated synthetic tester, showing one deleted run.](walkthrough/09-purge-audit.png)

*Synthetic purge audit: a fourth generated tester's run was actually deleted with reason “Fabricated or test data.” No human deletion request is implied.*

![Real Django Admin erasure ledger containing a hash and expiry for a synthetic tester.](walkthrough/10-erasure-ledger.png)

*Synthetic erasure ledger: the real purge records a round-scoped hash. The seed verifies that resending that tester's batch returns `410 tester_erased`.*

Generalized decisions remain after detailed evidence is purged. Backup restoration still requires the operator to [reapply the erasure ledger](../deploy/README.md); this walkthrough does not exercise backup restoration. [Governance](../GOVERNANCE.md) explains who controls changes today and what can continue without the maintainer.

## 6. Read the data label and check your record

![Public data label of the synthetic Signal Garden round, with declared events, property bounds, comments, retention, full fingerprint and limits.](walkthrough/11-data-label.png)

*Synthetic data only. This public page is generated from the same build definition the server enforces. It does not prove what other game code sends or what an operator stores, copies or deletes. The full hash is carried in the client configuration and local export; the short form is for recognition.*

The seed writes `label.json`, `export-pass.json` and `export-undeclared-event.json` into `WALKTHROUGH_DIR`. These exports simulate a local record; they are not a human consent session. The second changes one custom event name to an undeclared name. Run:

```bash
uv run --script contracts/playtests/verify_export.py --label "$WALKTHROUGH_DIR/label.json" "$WALKTHROUGH_DIR/export-pass.json"
uv run --script contracts/playtests/verify_export.py --label "$WALKTHROUGH_DIR/label.json" "$WALKTHROUGH_DIR/export-undeclared-event.json"
```

Actual output from this synthetic seed (first exit 0, second exit 1):

```text
PASS  Everything recorded in this export is declared on the label.
Data label 1a1d 7c3c 8489 cbc6  (Signal Garden (synthetic) · Fictional walkthrough studio · synthetic round)
Operator: Playtest Lab operator · contact not published
Export: 1 batches, 6 events, 0 comments, 0 omitted from local history

Export bound to this label: yes. Expected hash: not_given
Complete local record: yes
Server, round, build, collection, close, synthetic flag and definition match the label.
Declared use: checkpoint:garden_powered: 1, checkpoint:relay_repaired: 1, checkpoint:workshop_entered: 1, custom_event:relay_attempt: 1, run_finished: 1, run_started: 1

Not checked by this tool: other code in the game; what the server stored or deleted; who the operator is; when events happened; network metadata.
This check is for your own editable record, not certification. A 16-hex prefix is for recognition, not adversarial integrity.

FAIL  This export does not match the label.
Data label 1a1d 7c3c 8489 cbc6  (Signal Garden (synthetic) · Fictional walkthrough studio · synthetic round)
Operator: Playtest Lab operator · contact not published
Export: 1 batches, 6 events, 0 comments, 0 omitted from local history

Export bound to this label: yes. Expected hash: not_given
Complete local record: yes
  fail: undeclared_custom_event (batch 1, sequence 5, name session_probe)

Not checked by this tool: other code in the game; what the server stored or deleted; who the operator is; when events happened; network metadata.
This check is for your own editable record, not certification. A 16-hex prefix is for recognition, not adversarial integrity.
```

Older exports without a hash still check declarations but report `export_not_bound`; omitted history makes a partial check. See [the full format and limits](data-label.md).

## Reproduce locally

Run from the repository root with Python 3.11+ and `uv`. Use a free local port **18765**. The commands below isolate the database in a new temporary directory, disable optional reference adapters, and prevent loading an existing `.env`. They do not read the repository's `db.sqlite3` or import telemetry. The seed refuses an existing populated database.

```bash
uv sync --frozen
export PYTHONDONTWRITEBYTECODE=1
export DJANGO_ENV=walkthrough DJANGO_DEBUG=true
export PLAYTESTS_ADAPTER_REGISTRIES="" PLAYTESTS_COLLECTION_ENABLED=true
export PUBLIC_BASE_URL=http://127.0.0.1:18765
export WALKTHROUGH_DIR="$(mktemp -d)"
export DATABASE_URL="sqlite:///$WALKTHROUGH_DIR/db.sqlite3"
uv run python manage.py migrate --noinput
uv run python manage.py shell < docs/walkthrough/seed.py
uv run python manage.py runserver 127.0.0.1:18765 --noreload \
  > "$WALKTHROUGH_DIR/server.log" 2>&1 &
WALKTHROUGH_SERVER_PID=$!
```

The seed uses the Signal Garden manifest, core `standard-1` batch fixture, real configuration functions and batch receiver. It verifies paused rejection, accepted complete/partial/unfinished runs, actual tester erasure, `410` retry rejection, three surviving runs and an entirely synthetic set of rounds. The `status=503` and `status=410` log lines it prints are expected: they are the paused and erased uploads the seed checks. Expected final line:

```text
Synthetic walkthrough ready: 3 retained runs, 1 erased tester; paused and erased uploads rejected.
```

After the server starts, capture the pages with headless Chromium. Playwright and Pillow are temporary capture tools, not new server dependencies. The capture checks page responses, synthetic labels, partial/gap coverage, retention status, and image-size limits; it compresses PNGs without changing their pixels. The 12 checked-in PNGs total about 1.4 MB.

```bash
# Install Chromium if you do not already have a compatible Playwright browser:
uv run --with playwright==1.66.0 python -m playwright install chromium
uv run --with playwright==1.66.0 --with pillow==13.0.0 \
  python docs/walkthrough/capture.py
```

If the installed Python package requests a different browser revision, select an existing Chromium executable explicitly instead of downloading another copy. For a Linux cache layout:

```bash
export PLAYWRIGHT_CHROMIUM_EXECUTABLE="$(find "$HOME/.cache/ms-playwright" \
  -path '*/chromium-*/chrome-linux*/chrome' -type f | sort -V | tail -n 1)"
test -x "$PLAYWRIGHT_CHROMIUM_EXECUTABLE"
uv run --with playwright==1.66.0 --with pillow==13.0.0 \
  python docs/walkthrough/capture.py
```

Captures use a 1120 × 960 viewport; full pages or real element bounds determine the output height. Regenerating them changes synthetic IDs, timestamps and timing counters. No DOM, response, telemetry summary, or screenshot text is fabricated by the capture script. For local HTTP, it authenticates through the real login endpoint using an explicit same-origin request and CSRF token: Chromium's form submission can send `Origin: null` with `no-referrer`, which Django rejects. It does not verify interactive browser login or production TLS.

To inspect manually, open `http://127.0.0.1:18765/playtests/`. The disposable operator credentials are `synthetic-operator` / `synthetic-local-only`. This known account belongs only on this loopback development server. Stop the server when finished:

```bash
kill "$WALKTHROUGH_SERVER_PID"
```

Delete the temporary directory when you no longer need the synthetic database. See [the full setup guide](standard-telemetry.md) for production installation, permissions, Unity integration and pilot acceptance.
