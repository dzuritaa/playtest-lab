# Upgrading The Awakening from gtc-web

Machine-readable response contracts: [`v1/receipt.schema.json`](../contracts/playtests/v1/receipt.schema.json) describes the `201`/`200` receipt body, including UTC `Z` expiry; [`v1/errors.json`](../contracts/playtests/v1/errors.json) maps API error codes to allowed HTTP `statuses`, client `action` (`retry`, `split`, `stop`) and whether `Retry-After` is expected. The catalog includes Nginx storage errors (`502`/`503`/`504`) and starter adapter conflicts. External adapters that introduce new conflict codes must document their extensions; invalid/too-large adapter failures still map to `schema_invalid`/`payload_too_large`. Split oversized batches; quarantine a single oversized event rather than retrying it forever.

*The Awakening of Cthulhu* is live on itch.io and sends playtest telemetry to the private GTC website (`gtc-web`, apps `playtests` and `alumni`). This guide moves collection to a standalone Playtest Lab without changing `gtc-web` and without re-issuing the IDs baked into the shipped build. The client change is the endpoint URL only.

Do not run `migrate` against a restored `gtc-web` database. Its `playtests` history (`0001`–`0015`) and its `alumni` app do not match this repository. Configuration and data move through a read-only export and the `import_playtest_config` command.

## Select the contract for each build

For Awakening 0.12.0 through 0.15.0, install the [updated Awakening package](reference-adapters.md) and preserve the exported `awakening-8` build and its [version-specific ruleset](../contracts/playtests/awakening-8/README.md). Check the configuration with a dry run before routing traffic. If a ruleset is missing, update the package and retry with the original export. Keep earlier builds on their original adapters.

## Example from Awakening 0.11.0

As of 2026-12-18, from the game's version log (`docs/playtests/versiones.md`, entry `0.11.0`, exported from `0e4882d`) and its Unity capture code (`unity/Assets/Awakening/Core/Playtest/PlaytestCapture.cs`, `PlaytestOutbox.cs`):

| Item | Value |
| --- | --- |
| Build | `0.11.0`, Unity 6000.3 WebGL export, public demo on itch.io (its own custom C# client, not the `gg.gametimecontinuum.playtest-lab` SDK) |
| Wire format | `POST {endpoint}` with `schema_version: "1.0"`, `participation_version: "playtests-v1"`, `adapter: "awakening-7"`; the start event carries `ruleset: "alignment-9"` |
| Endpoint | Baked at export into `unity/Assets/Awakening/Resources/Data/playtest-config.json` (`enabled`, `endpoint`, `collection_id`, `build_id`, `round_id`); the copy in the game repository is empty. The client accepts only `https://…/api/playtests/v1/batches/` |
| Baked IDs | `collection_id`, `build_id`, `round_id` of the GTC round opened for that release. Every release so far got a new build and round, so each itch upload carries its own IDs |
| Client IDs | Random UUIDv4 `tester_id` per round (kept on the device), `run_id`, `session_id`, `batch_id`, `event_id`; consent is remembered per `round_id` |
| Browser origin | `https://html-classic.itch.zone` (itch.io's HTML game iframe), set as the round's `browser_origin` and in the origin allowlist |
| Batching | Up to 32 events per batch, at most one comment, 64 KiB body |
| Offline queue | IndexedDB; at most 5,000 events and 8 MiB; jobs older than 7 days are dropped on the device |

How the client reacts to responses (`PlaytestOutbox.Completed`):

- `200`/`201` with a valid receipt (`receipt_id`, `batch_id`, `accepted_events`, `accepted_comment`, and `run_expires_at` ending in `Z`): the batch leaves the queue.
- `413`: the batch is split in two with new `batch_id`s and the same event IDs.
- Network failure, `429` or `5xx`: retried with exponential backoff (at most 120 s, with jitter), honouring `Retry-After`.
- **Any other status** (`400`, `403`, `404`, `409`, `410`, `415`, `422`): the run is stopped on the device and all its queued batches are blocked for good.
- Each queued batch and each run remember the endpoint they were created for. A build only sends batches whose endpoint equals its own configured endpoint.

Two consequences drive the cutover:

1. During the switch the new server must answer `503` (paused), never `404` (unknown collection). Import the IDs before players can reach the new endpoint.
2. Runs started on a build with the old endpoint are never sent to a new endpoint. A new build cannot drain old queues.

## What is imported

`import_playtest_config` reads the JSON list written by `manage.py dumpdata` on `gtc-web`. The command is a thin CLI over `apps/playtests/importer.py`.

| gtc-web | Playtest Lab | Kept |
| --- | --- | --- |
| `alumni.Studio` | `registry.Studio`, matched by `slug` | `slug`, `name`. Owner, members and public profile fields are not imported |
| `alumni.Project` | `registry.Project`, matched by studio and `slug` | `slug`, `title` |
| `playtests.PlaytestProject` | `PlaytestProject` | Primary key, `is_enabled`, `is_archived` |
| `playtests.PlaytestBuild` | `PlaytestBuild` | Primary key (`build_id`), `label`, `source_revision`, `adapter`, `ruleset`, `release_notes`. The adapter and ruleset must exist in `adapters_builtin/registry.json` (or a configured external registry) |
| `playtests.PlaytestRound` | `PlaytestRound` | Primary key (`round_id`), `collection_id`, question, profile, `browser_origin`, open/close/revoke dates (`opened_at`, `closes_at`, `collection_revoked_at`). Created with **collection paused**; `comments_enabled` defaults to on. **Note:** the imported window and `upload_deadline` (`closes_at + 7 days`) carry over unchanged and remain immutable once open. |

With `--include-runs`, for every run whose `expires_at` is still in the future:

- testers, runs, sessions, events and receipts keep their client IDs, receipt IDs and content hashes, so a retried batch gets its original receipt (`200`);
- every event and comment passes the same contract checks as `POST /batches/`: each stored event is wrapped in a one-event batch with the run's real IDs and checked by `ingestion.load_batch` (deployment limits, strict JSON, closed adapter schema, event-local invariants) and `check_identity` (round, build, adapter, ruleset). An unknown or identity field, an out-of-range value or an over-long comment rejects the import, even when the export's hash was recomputed to match;
- events are stored through `ingestion.event_row`, so payload normalization, size and content hash are computed exactly as ingestion computes them; an export hash or size that differs rejects the import;
- `first_received_at` and `expires_at` are copied, never extended: data is still deleted six months after its first receipt on `gtc-web`;
- comments are redacted with this server's rules (`gtc-web` stored them verbatim) and keep the hash of the original wire comment;
- every run is replayed by `replay.replay_run`, which validates the whole stream with this repository's adapter code and stores the summary and incremental stream state;
- the project's retained budget is charged for the imported data; daily counters are left alone.

Expired runs are skipped and counted in the report.

Not imported: memberships (user accounts are separate; assign readers and reviewers here), design decisions, budgets, rate windows and traffic aggregates. They are listed under `ignored` in the report.

Behaviour:

- **Dry-run by default.** Without `--apply` the command runs the whole import inside a transaction, prints the report and rolls back.
- **One transaction.** With `--apply`, everything is written or nothing is. A rejected event, comment or run rolls back the configuration imported before it as well.
- **Idempotent.** Re-running the same export creates nothing and reports every row as `unchanged`.
- **Mismatches are rejected.** An existing row whose identity differs from the export (another `collection_id`, `source_revision`, adapter or ruleset, studio name, registry mapping, run content…) aborts the import and names the model, key and fields. Operational state changed here after the import (paused, enabled, archived, closed) is not compared and is kept.

## Cutover

### 0. Prepare Playtest Lab

Deploy and migrate as in [operations.md](operations.md), installing the optional Awakening reference package (see [reference-adapters.md](reference-adapters.md)) and setting:

```dotenv
PLAYTESTS_COLLECTION_ENABLED=true
PLAYTESTS_ALLOWED_ORIGINS=https://html-classic.itch.zone
PLAYTESTS_ADAPTER_REGISTRIES=adapters_builtin/awakening.registry.json
```

Schedule `purge_playtests` before importing any runs.

### 1. Export from gtc-web (read-only)

Run on a machine with `gtc-web`'s production settings, preferably with a read-only database role. `dumpdata` only reads. Do not use `--natural-foreign` or `--natural-primary`.

Configuration only:

```bash
python manage.py dumpdata \
  alumni.studio alumni.project \
  playtests.playtestproject playtests.playtestbuild playtests.playtestround \
  --indent 1 --output playtest-config.json
```

Configuration and runs (after the `gtc-web` round is paused, step 4):

```bash
python manage.py dumpdata \
  alumni.studio alumni.project \
  playtests.playtestproject playtests.playtestbuild playtests.playtestround \
  playtests.playtesttester playtests.playtestrun playtests.playtestsession \
  playtests.playtestevent playtests.playtestcomment playtests.playtestreceipt \
  --indent 1 --output playtest-runs.json
```

Both files list studio owner and member user IDs; the runs file also holds telemetry and verbatim comments. Treat both as private: move them over an encrypted channel and delete them after the import.

`apps/playtests/testdata/gtc_web_export.json` is a synthetic export in exactly this shape.

### 2. Import the configuration

```bash
python manage.py import_playtest_config playtest-config.json           # dry-run report
python manage.py import_playtest_config playtest-config.json --apply   # write
```

Check the report: one `registry.studio`, `registry.project` and `playtests.playtestproject`, and every build and round of the game. All imported rounds are paused. Assign memberships in `/admin/`.

> **Deadline pre-flight check:** The imported round keeps its original `opened_at`, `closes_at`, and `upload_deadline` (`closes_at + 7 days`, capped at 30 open days + 7 late days), and those dates are immutable once a round has opened. Once `upload_deadline` passes, Playtest Lab answers `410 collection_closed`, which the live Awakening client treats as fatal (permanently stopping runs on the device). Before switching the live build, check the imported round's `closes_at` and `upload_deadline` in `/admin/` (or the import output). Schedule the cutover—including drain and unpause—well before `closes_at`. If the live round is already near or past its deadline, **do not reuse it**: create a new build and round directly on Playtest Lab and ship a new build with those new IDs instead.

### 3. Verify with a synthetic receipt

Never post synthetic data to the live round. In `/admin/`, create a throwaway project, build (`awakening-8`, `alignment-13` for 0.15.0) and round on Playtest Lab, open it and unpause it. Then send a published fixture with that round's IDs and ruleset:

```bash
jq --arg c "$COLLECTION" --arg b "$BUILD" --arg r "$ROUND" \
  '.collection_id=$c | .build_id=$b | .round_id=$r | .events[0].data.ruleset="alignment-13"' \
  contracts/playtests/awakening-8/fixtures/page.json > /tmp/batch.json
curl -si -X POST https://lab.example.org/api/playtests/v1/batches/ \
  -H 'Origin: https://html-classic.itch.zone' -H 'Content-Type: application/json' \
  --data-binary @/tmp/batch.json
```

Expect `201` with `Access-Control-Allow-Origin: https://html-classic.itch.zone` and a `run_expires_at` ending in `Z`. Repeat it: `200` with the same `receipt_id`. A preflight (`OPTIONS` with `Access-Control-Request-Method: POST`) returns `204`. Pause the throwaway round and post a fresh batch with a new `batch_id`. Expect `503 collection_paused` with `Retry-After`. Check the imported IDs and paused state separately in the admin. Revoke the throwaway round, then delete its synthetic run instead of waiting six months for it to expire:

```bash
python manage.py purge_playtest_telemetry --round <throwaway round UUID> --reason operator_error
python manage.py purge_playtest_telemetry --round <throwaway round UUID> --reason operator_error \
  --operator <your operator username> --apply
```

The first command is a dry run. The second deletes the run, releases its retained quota and records an audit row (who, when, reason, counts) visible in `/admin/`.

### 4. Switch the build

1. Export the client again from the commit of the live build, changing only `endpoint` in `playtest-config.json` to `https://<playtest-lab-host>/api/playtests/v1/batches/`. Keep `enabled`, `collection_id`, `build_id` and `round_id` as they are. Check the exported file before uploading.
2. Upload it to itch.io and make it the playable file. Keep the previous upload hidden for rollback.
3. **Drain window.** Leave the `gtc-web` round collecting for a while (for example 24 hours). Players who still have the old page open keep sending to `gtc-web`; anyone who loads the page gets the new build. New runs post to Playtest Lab, receive `503` and keep their batches queued.
4. Pause the round on `gtc-web` (`collection_paused`). Old-build devices get `503` and keep retrying until their 7-day queue limit, then drop those batches. That data never reaches either server.
5. Optional: export with runs (step 1) and import them: `import_playtest_config playtest-runs.json --include-runs`, then again with `--apply`. Runs keep their history for review; they cannot continue on the new endpoint (see above).
6. Unpause the imported round on Playtest Lab in `/admin/`. Queued new-build batches arrive within about two minutes.

Keep the gap between steps 2 and 6 well under 7 days **and well before the imported round's `upload_deadline` (`closes_at + 7 days`)**, or new-build devices will either drop queued batches locally or hit `410 collection_closed` and stop their runs permanently.

What happens to queued batches, by where they were created:

| Created on | Sent to | Outcome |
| --- | --- | --- |
| Old build, before the `gtc-web` pause | `gtc-web` | Stored there. Imported with `--include-runs` if still unexpired |
| Old build, after the `gtc-web` pause | `gtc-web` | Retried until the 7-day limit, then dropped on the device |
| New build, before the Playtest Lab unpause | Playtest Lab | Retried on `503`, then stored after the unpause |
| New build, after the unpause | Playtest Lab | Stored |

A run started on the old build and continued after a reload stays bound to the old endpoint. The new build does not send it.

### 5. Verify

- `/admin/` and the review screens show new runs in the imported round; `playtest_status` shows `traffic_last_24_hours.accepted_events` growing and no growth in `rejected` or `conflicts`. Those counters only cover requests admitted past the collection checks.
- No `404`, `409`, `410` or `422` responses on the ingestion endpoint: each of those stops a run on the device. Look for them in the application log (Gunicorn/Django output, e.g. `docker compose logs web`), not in the Nginx access log, which is off for `/api/playtests/v1/batches/`. Requests refused before admission (unknown collection `404`, closed round `410`, invalid batch `422`) are not counted by `playtest_status`; the log shows them as `playtest_admission_rejected status=<code>`. Every 4xx and 5xx response on the endpoint is also logged as `playtest_http_response status=<code>`. By design these lines carry the status code only: no URL, `collection_id`, run or tester ID, so they cannot be filtered by round. Read them together with the time you unpaused the imported round and with its review screen; if the instance serves other games, a spike right after the unpause points at the cutover.
- After `--include-runs`, `reconcile_playtest_budget --project <playtest project UUID>` (dry-run) shows `before` equal to `expected`.

### Future releases

Create each new build and round directly on Playtest Lab and bake its IDs and endpoint into the export. Nothing more needs importing.

## Rollback

- **Before the itch.io upload:** nothing reached players. Leave the imported rounds paused, or archive the project.
- **After the upload:** make the previous upload playable again on itch.io and unpause the `gtc-web` round. New loads post to `gtc-web` again. Runs started on the Playtest Lab build stay bound to that endpoint: keep the Playtest Lab round collecting until they drain (or pause it, and they are dropped after 7 days on the device). Their data stays on Playtest Lab; there is no export back to `gtc-web`.

Because both servers use the same `collection_id`, `build_id` and `round_id`, either build works against its own server at any time. A run lives on exactly one server, the one its endpoint names.
