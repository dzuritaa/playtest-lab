# Ingestion internals

Machine-readable response contracts: [`v1/receipt.schema.json`](../contracts/playtests/v1/receipt.schema.json) describes the `201`/`200` receipt body, including UTC `Z` expiry; [`v1/errors.json`](../contracts/playtests/v1/errors.json) maps API error codes to allowed HTTP `statuses`, client `action` (`retry`, `split`, `stop`) and whether `Retry-After` is expected. The catalog includes Nginx storage errors (`502`/`503`/`504`) and starter adapter conflicts. External adapters that introduce new conflict codes must document their extensions; invalid/too-large adapter failures still map to `schema_invalid`/`payload_too_large`. Split oversized batches; quarantine a single oversized event rather than retrying it forever.

How `POST /api/playtests/v1/batches/` turns one batch into stored events, a receipt and an updated run summary, and how that work stays correct under concurrency. Code: `apps/playtests/receiver.py` (HTTP edge), `apps/playtests/ingestion.py` (transaction), `apps/playtests/replay.py` (canonical hashing, full replay and derived-state persistence shared with rebuild and import), `apps/playtests/adapters/state.py` (resumable state).

## Guarantees

- **All or nothing.** Events, the optional comment, the derived summary, the stream state, the receipt and the budget charge commit in one transaction. A `201` or `200` means the events are stored.
- **Idempotent receipts.** The same `batch_id` with the same content returns the original receipt with `200`. Matching receipts remain available at all four daily/retained quota ceilings without a new charge. Schema, origin, collection lifecycle, expiry and rate checks still apply. Different content under a stored `batch_id`, or a stored event ID/sequence with different content, returns `409 content_conflict` and changes nothing.
- **Summary equals a full replay, or is explicitly pending.** After every accepted batch, `PlaytestRun.summary` and `has_gaps` are exactly what validating and summarizing all stored events of the run in sequence order would produce, except when the batch needed a replay of more than `MAX_INLINE_REPLAY_EVENTS` stored events. Then the summary is marked pending and `rebuild_playtest_summaries` restores it (see [Bounded replay](#bounded-replay)). `apps/playtests/test_ingestion_incremental.py` checks equivalence over random in-order, gap-filling, shuffled and repeated batch sequences for every adapter, and the deferred path on a 20,000-event run.
- **Quotas never overshoot.** Per-run, per-session, per-comment and project budget limits hold under concurrent batches.

## Admission order

`receiver.batches()` rejects cheaply before any write:

1. Method, `PLAYTESTS_COLLECTION_ENABLED`, exact `Origin` allowlist, preflight.
2. Media type and body size; strict JSON; envelope and adapter schema; within-batch invariants (`validate_batch`).
3. Collection lookup by `collection_id` (`404` when unknown), then collection eligibility, round origin, `check_identity()` and an indexed active erasure-ledger check before any rate charge or write. An erased tester receives `410 tester_erased`; the live Awakening client (`godot/core/playtest_client.gd`, `_completed`) rejects the local run on this terminal 4xx status rather than retrying. The same check repeats under the project lock, preventing an in-flight upload from surviving an applied tester erasure. A read of the project budget rejects exhausted current-day or retained event/byte quotas before charging rate windows, except a matching stored receipt; changed content under its batch ID remains `409`. An old daily quota does not block a new UTC day. This unlocked snapshot is an early rejection only; the conditional budget charge under the transaction remains authoritative under concurrency. Eligible traffic consumes the per-project bucket (120/min by default), then the global circuit breaker (1200/min, with the first six requests/min reserved per project even when the breaker is full), then the per-run bucket with burst. The global ceiling must remain greater than the project ceiling. A round with `require_browser_origin=True` rejects a missing `Origin` with `403 origin_denied`; it must have a configured exact HTTPS `browser_origin`. The default is off for native/non-browser engines. A supplied origin must always match the allowlist and the round. These checks repeat under lock. The collection identifier is public in shipped builds, not a secret; see the threat model.
4. `receive_batch()`:
   1. Locate the collection's project and round. `PlaytestProject.save()` normally creates its budget row; the fallback insert occurs only after locked admission and erasure checks.
   2. Open the transaction; take the locks below; re-check the collection window (`collection_error`) and, in `check_identity()`, that `round_id`, `build_id` and `adapter` match the round and every non-None ruleset returned by `Adapter.ruleset_of(event)` equals the build's. Adapters without that optional hook do not pin event rulesets; see [the interface](adding-an-adapter.md#optional-ruleset-pinning).
   3. Lock the run row; a stored receipt for `batch_id` answers `200` or `409` here.
   4. Create the tester and run if new; otherwise check run expiry (`410`), round, tester and coverage (`409`).
   5. Receipt count, new-session count (`429`).
   6. Deduplicate: load only stored events whose ID or sequence appears in the batch, at most 128 rows, because each of the 64 incoming IDs and sequences can match a different stored row. Equal hashes are repeats; different hashes are `409`. `event_row()` computes each new event's stored form (normalized payload, canonical size, `replay.event_hash`).
   7. Run-wide stream validation of the new events (`409`/`422`), incrementally when possible (next section). A replay of more than `MAX_INLINE_REPLAY_EVENTS` stored events is deferred instead.
   8. Comment redaction, comment conflict and comment quota.
   9. Early budget check from the budget row as read (no lock): obvious overflows return `429` before any write.
   10. Write events, comment, summary, stream state and receipt.
   11. Charge the budget with one conditional `UPDATE` (last write). If the quota was reached concurrently, the update matches no row. The batch rolls back with `429`.
   12. For a new tester in a [capped round](cloud.md), count retained tester IDs under the budget lock. PostgreSQL `READ COMMITTED` sees the previous holder’s committed tester plus this transaction’s own tester. An excess rolls back the entire batch and charge with `429 quota_exceeded`.

## Lock order

Every code path takes row locks in this order and never in reverse:

| Order | Row | Ingestion (`receive_batch`) | Purge, rebuild, reconcile, import |
| --- | --- | --- | --- |
| 1 | `PlaytestProject` | `FOR SHARE` | `FOR UPDATE` (with `lock_timeout` 1 s on PostgreSQL, except import) |
| 2 | `PlaytestRound` | `FOR SHARE` | not locked |
| 3 | `PlaytestRun` | `FOR UPDATE` | `FOR UPDATE` (purge, via `select_for_update`); rebuild and import write under the project lock |
| 4 | `PlaytestBudget` | conditional `UPDATE`, then participant count when needed | read and written under the exclusive project lock |

Consequences:

- **Batches of different runs of one project run in parallel.** Share locks on the project and round rows do not conflict with each other. Batches of the same run serialize on the run row, which also makes simultaneous retries of one batch return one `201` and one `200`.
- **The budget row is the only project-wide serialization point**, and only between the conditional `UPDATE` and commit. Only the participant count for a new tester in a capped round runs in that interval. Project creation normally inserts it ahead of batches; only legacy missing-budget rows need a fallback insert after admission. The global rate-window row and hourly traffic counter are additional short instance-wide serialization points; size raised policies to measured database capacity.
- **Maintenance never overlaps a batch of the same project.** `purge_playtests` (`retention._purge_group`), `reconcile_playtest_budget` (`retention.reconcile`), `import_playtest_config --include-runs` take the project row `FOR UPDATE`. That waits for in-flight batches and blocks new ones, so their read-modify-write of the budget, orphan tester deletion and summary rewrite cannot race ingestion. Under sustained traffic on one project, purge and reconcile can hit their 1 s `lock_timeout`; purge reports `purge_batch_failed`; rebuild reports failures per run and continues to the next candidate. Permanently failed runs are excluded from scheduled passes until an explicit retry. Rebuild replays outside the project lock and compares the run after taking the lock before writing.
- **Round lifecycle and project edits wait for in-flight batches.** `PlaytestRound.open()`, `close()` and `revoke()` lock the round row `FOR UPDATE`; saving a project (enable, disable, archive) updates its row. Both conflict with the share locks, so a batch admitted before a close commits first, and any batch after it sees the new state.
- **SQLite** has no row locks: `FOR SHARE` is skipped and `select_for_update()` is a no-op, and SQLite serializes writers. Concurrency guarantees are verified on PostgreSQL only (`test_ingestion.ReceiverConcurrencyTests`, `test_ingestion_concurrency`, `test_retention_concurrency`, `test_summary_concurrency`).

## Incremental state

`PlaytestRunState` (one row per run, deleted with it) stores:

| Field | Meaning |
| --- | --- |
| `version` | `"<format>:<adapter>:<STATE_VERSION>:<SUMMARY_VERSION>"` |
| `last_sequence` | Highest stored sequence |
| `event_count` | Stored events, for the `max_sequence` quota without counting rows |
| `stream` | The adapter's `StreamValidator` attributes: per-session last events and starts, singletons, terminal flag, previous event, adapter-specific sets (annual months, talents, capstones, waves…) and the `has_gaps` counters |
| `summary` | The adapter's `RunSummary` attributes: clocks, phase totals, exact counters and bounded display samples |

Both folds are plain objects whose attributes are dicts, lists, sets, tuples, `Counter`s and JSON scalars. `adapters/state.py` encodes them as tagged JSON, so adapters need no serialization code. Restoring checks that the stored attribute names equal a freshly constructed object's; any difference is treated as stale state.

### Common path

A batch whose new events all have sequences above `last_sequence`, against state with the current `version`, is an **append**. The stored folds are restored, fed only the new events, and saved again. Stored events are not read back. A brand-new run starts from empty folds. Per-append work is bounded by the new batch (at most 64 events) and compact state limited by schema domains, session ceilings and sample caps. `LongRunBenchmarkTests` exercises an active `awakening-6` run with 20,000 events, checks SQL work at the beginning and end, and asserts summary/fold serialized size and bounded run-page rendering.

### Full replay

`replay.replay()` is the single full-replay implementation; `replay.replay_run()` adds the write of summary, `has_gaps` and resumable state. Ingestion fallback, `importer.py` (`import_playtest_config`) and `summaries.rebuild` all use them. Every path supplies string client session UUIDs, recomputes `has_gaps`, and writes a fresh summary and resumable state. Rebuild uses a direct update under its project lock, without calling model relationship validation per run.

A batch needs a full replay when:

- it fills a gap or arrives out of order (a new sequence ≤ `last_sequence`);
- the state row is missing: runs stored before migration `0002`, imported runs whose state was not built, runs marked pending (below), or manually deleted state;
- `version` differs: the adapter's `SUMMARY_VERSION` or `STATE_VERSION`, or the encoding format, changed;
- the stored attributes no longer match the code;
- the adapter does not support incremental state (below), for every batch after a run's first.

A batch with no new events (a repeat under a new `batch_id`) against current state changes neither the summary nor the state.

### Bounded replay

A full replay inside a request reads at most `replay.MAX_INLINE_REPLAY_EVENTS` (2,000) stored events. The stored count comes from the state row, or from one indexed `COUNT` when there is none; no payload is read to decide.

- **Run with at most 2,000 stored events:** the stored events are loaded, merged with the new ones, validated and summarized from scratch, and summary and state are rewritten in the same transaction, as before.
- **Larger run:** the batch still passes every contract, identity, deduplication, conflict and quota check, and its events, comment and receipt are stored. The run-wide stream check and the summary are deferred: `replay.mark_stale()` clears `summary`/`summary_version` and deletes the state row. Later batches of that run take the same path (no state to resume) until maintenance rebuilds it. No stored payload is read in the request; `GapFillBoundTests` asserts this, and the statement count, for a gap fill on a 20,000-event run.

Reviewers see the pending state: the run page shows "Summary rebuild pending", and the round page counts runs that need a rebuild. Pending, stale and failed summaries contain no gameplay metrics. Cohort outcome/time/action aggregates and percentages use only current summaries; `observed_runs` is that sampled denominator, while `runs`/`testers` describe the selected sample and `total_runs` the full selection. `summary_unavailable` counts unavailable summaries throughout the selection, independently of the sample cap. Tables say “Unavailable”, exports flag each affected run, and summary-based filters require a current summary, reporting `summary_filter_exclusions` for unavailable runs in the tester/round scope before those filters. A missing summary is never the ordinary `unknown` filter category. `summaries.pending_rebuild()` returns the number of unexpired runs waiting, excluding marked failures, for status reporting. `rebuild_playtest_summaries --apply` selects them like any stale summary and restores the full-replay result and state; the next appends are incremental again.

Trade-off: events of a deferred batch are checked against the closed schema and within-batch invariants, but cross-batch stream invariants run at rebuild. If the stored stream breaks one, rebuild lists the run under `failed`, rolls back its derived-state changes and marks it failed for explicit retry; the events remain in the timeline and export. Only clients that hold the run's own `run_id` can write to it. Each deferred batch costs at most one indexed `COUNT`; together with the per-run rate (`requests_per_run_per_minute`), this bounds gap-fill amplification to O(batch) instead of O(run).

Rebuild records permanent failures in `rebuild_failed_at` and `rebuild_error`, logs only the exception type, and skips those runs in scheduled passes. Status reports them as warnings; they do not fail readiness. After fixing the cause, run `rebuild_playtest_summaries --apply --retry-failed`; a successful replay or a valid summary write during ingestion clears the failure marker. Transient database errors remain eligible for a later scan. Carry the JSON `next_after` into `--after` until it is `null`, then begin a new scan from zero. A failed early run therefore cannot occupy every scheduled pass.

Changing a `STATE_VERSION` without a `SUMMARY_VERSION` bump keeps current summaries; large active runs then go pending on their next batch and catch up on the next rebuild.

### Adapter interface

Incremental support is optional and declared by the adapter module, so a new adapter works without it:

- **Full-replay default:** `validate_stream(items, coverage) -> has_gaps` and `RunSummary(coverage)` with `add(session_id, event)` and `result()`. Every batch replays the run.
- **Incremental:** additionally `StreamValidator`, a subclass of `adapter_api.StreamFold` whose `feed(items)` checks events in ascending sequence order that follow everything fed before, calling the shared `StreamFold.feed(items)` after base invariant checks. Adapter-specific subclasses call their parent first, then check their own invariants. Keep the original order of checks so the first error for a stream is unchanged: each layer (base checks, then adapter-specific ones) runs over the new events in turn, as `awakening3`–`awakening5` do. `validate_stream` should become a thin wrapper that feeds a fresh validator.
- Bump the module's `STATE_VERSION` (default `1`) when a fold's attributes or their meaning change without a `SUMMARY_VERSION` change. Stale state is never wrong, only replayed once per run (inline, or by rebuild for runs above the replay bound).

The registry exposes this through `Adapter.state_version` (`None` means full replay only), `Adapter.start_state(coverage)` and `Adapter.resume_state(coverage, stream, summary)`.

## Fair global admission

The project window is charged first. Its first `requests_reserved_per_project_per_minute` requests (default 6) are admitted even if the global window is full. They count toward the global counter while room remains; that counter never exceeds `requests_global_per_minute` (default 1200). Requests beyond the reservation require global room. Every request still passes its project and run ceilings, including receipt retries.

With identical project policies, for P projects the conservative maximum admitted per minute is `min(P * requests_per_project_per_minute, requests_global_per_minute + P * requests_reserved_per_project_per_minute)`: by default `min(120P, 1200 + 6P)`. With overrides, use `min(sum(project_rates), global_rate + sum(project_reservations))`. A project may spend its own reservation on abusive traffic; the reserve cannot protect that project's players from another sender targeting the same public collection. Edge controls and the DB connection/time limits remain necessary.

`receive_batch()` returns `Accepted(receipt, created, new_payload_bytes)`, so the HTTP layer records only newly stored payload bytes without modifying the receipt model instance.

## Instance-wide serialization points

Two rows serialize admitted traffic across projects: `PlaytestRateWindow(pk="global")` is locked while charging the global admission window, and the current-hour `PlaytestTrafficHour` row receives an atomic metrics update for each admitted response. These are short instance-wide writes outside the ingestion transaction. Per-run locking therefore does not imply unlimited cross-project write concurrency. The per-project `PlaytestBudget` row also serializes the final conditional quota charge within a project; measure contention at all three points when sizing workers or raising limits.

## Budget accounting

`PlaytestBudget` holds, per project:

- `daily_events`, `daily_bytes` and `quota_day`: admission for the current UTC day, reset when `quota_day` changes. Never refunded.
- `retained_events`, `retained_bytes`: what is stored now. Purge subtracts what it deletes; `reconcile_playtest_budget` recomputes them from stored rows.

A batch charges its new events and `byte_count` = new event bytes (`size_bytes`, the canonical event JSON) + `receipt_metadata_bytes` (256) + the canonical comment JSON when a new comment is stored. Repeats charge nothing.

The charge is one statement:

```sql
UPDATE playtests_playtestbudget
SET daily_events = CASE WHEN quota_day = :today THEN daily_events + :n ELSE :n END,
    daily_bytes  = CASE WHEN quota_day = :today THEN daily_bytes + :b ELSE :b END,
    quota_day = :today,
    retained_events = retained_events + :n,
    retained_bytes  = retained_bytes + :b
WHERE project_id = :project
  AND retained_events <= :max_retained_events - :n
  AND retained_bytes  <= :max_retained_bytes - :b
  AND (quota_day <> :today OR quota_day IS NULL
       OR (daily_events <= :max_daily_events - :n AND daily_bytes <= :max_daily_bytes - :b));
```

Under PostgreSQL `READ COMMITTED`, a concurrent writer of the row makes this statement wait and then re-evaluate the `WHERE` clause on the committed row, so the check and the increment are atomic. Zero rows updated means `429 quota_exceeded` with `Retry-After: 86400`.

`import_playtest_config --include-runs` (`importer.py`) adds the imported runs' `charges()` to the retained counters under the project lock and leaves daily counters unchanged. Imported events pass the same contract checks as ingestion, with retired adapters explicitly allowed for historical runs (`load_batch(..., allow_retired=True)` on one-event batches rebuilt with the run's IDs, then `check_identity`), are stored through `event_row()` with the same content hash, and each run is replayed by `replay_run()`; any rejection rolls back the whole import.

## Bounded histories and review

Awakening speed changes, threat decisions, annual snapshots, cornered threats and checkpoints retain the **first 32 observations** per history in summaries/state; Lane Heroes wave observations use the same cap. Small schema-domain histories remain complete and bounded: at most six known talents and six unique capstones per run, and at most 24 rite months. `awakening-6` caps `madness_dread` at 1,000,000,000 in its schema. Current summary versions, which also key the resumable state: `awakening-5:5` and `awakening-6:4`. `history_samples` records received/sample counts and truncation. Shared pages disclose sampling. Speed-transition, threat, cornered-threat and grace counters, plus Madness totals/maxima, cover all received events; annual chart distributions describe the bounded snapshot sample. Full evidence stays in the paginated event timeline and streamed run export. Summary versions changed, so run the rebuild command after upgrading.

Run pages fetch only one timeline page. Round pages load at most `cohort_limit` summaries and one listing page; cohort aggregates are cached for 30 seconds per round, summary version, filters and policy. Aggregate counts may lag ingestion/purge/rebuild by that TTL; the listing and exports use current visibility. No individual run payload or tester ID is stored in the cohort cache. `last_received_at` is maintained in the ingestion transaction and backfilled from receipts by migration; review queries need no receipt join. Listing counts are reused for aggregation. Evidence selection is a numeric run ID, validated against visible, unexpired runs in the same round, with no unbounded run dropdown.

## Operator policy

`settings.PLAYTESTS_INGESTION_LIMITS` is a dictionary parsed from the JSON environment setting. Every override must be a positive integer. Wire/run ceilings in `contracts/playtests/v1/limits.json` can only be tightened; rate, budget and review defaults in `apps/playtests/policy_defaults.json` can be raised or lowered within `policy.POLICY_MAXIMA`. `policy.py` registers `playtests.E010` at application startup, surfaced by `manage.py check`, and fails closed on invalid runtime reads. Supported keys:

- Payload: `max_body_bytes`, `max_event_bytes`, `max_events_per_batch`, `max_json_depth`, `max_clock_ms`, `max_comment_characters`.
- Run quotas: `max_sequence` (maximum retained event count), `max_session_count`, `max_comments_per_run`, `max_receipts_per_run`.
- Rate ceilings: `requests_global_per_minute`, `requests_per_project_per_minute`, `requests_per_run_per_minute`, `requests_per_run_burst`, `requests_reserved_per_project_per_minute`.
- Project quotas: `max_project_events_per_day`, `max_project_payload_bytes_per_day`, `max_project_retained_events`, `max_project_retained_payload_bytes`.
- Review: `page_size`, `max_page_size`, `cohort_limit`; page size also respects `max_page_size`.

Raw bytes, all parsed Unicode keys/values, schema constraints and within-batch invariants are validated before rate admission or hashing. Invalid Unicode or U+0000 in any string value or object key, including nested strings, produces `400 invalid_json`, including when round comments are disabled. Deployment policy cannot loosen the wire contract; tightening a quota can prevent further uploads to runs already above it.

Operational upper bounds are 1,000,000 for each request rate/reservation/burst, 1,000,000,000 events per project budget, 1 TiB per byte budget, 1,000 per page size and 100,000 per cohort. These are validation bounds, not throughput promises. Keep global rate greater than project rate, reservation no greater than project rate, event size no greater than body size, and page size no greater than maximum page size; violations fail E010.

Operators may edit `PlaytestProject.ingestion_limits` in admin: a JSON object with any project/run rate, reservation, burst or project budget key, inheriting unset values from server policy. Global rate, wire ceilings and review paging remain instance-wide. Both pre-rate admission and the locked conditional budget charge read the effective project policy; lowering a budget never refunds counters. Validate existing overrides with `manage.py check --database default` before changing server policy. Example: `PLAYTESTS_INGESTION_LIMITS='{"requests_global_per_minute":6000,"requests_per_project_per_minute":600}'`, with a project's `{"requests_per_project_per_minute":1200,"max_project_events_per_day":200000}`. Preserve proxy/DB limits and measure capacity before raising load.
