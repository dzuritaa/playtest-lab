# Versioning and Compatibility

Machine-readable response contracts: [`v1/receipt.schema.json`](../contracts/playtests/v1/receipt.schema.json) describes the `201`/`200` receipt body, including UTC `Z` expiry; [`v1/errors.json`](../contracts/playtests/v1/errors.json) maps API error codes to allowed HTTP `statuses`, client `action` (`retry`, `split`, `stop`) and whether `Retry-After` is expected. The catalog includes Nginx storage errors (`502`/`503`/`504`) and starter adapter conflicts. External adapters that introduce new conflict codes must document their extensions; invalid/too-large adapter failures still map to `schema_invalid`/`payload_too_large`. Split oversized batches; quarantine a single oversized event rather than retrying it forever.

Playtest Lab separates four independent version axes so games can evolve without breaking transport or rewriting stored runs.

## Version axes

| Axis | Where it lives | Current value(s) | When to bump |
|---|---|---|---|
| **Envelope version** (`schema_version`) | `contracts/playtests/v1/envelope.schema.json` (`$id: urn:playtest-lab:envelope:1.0`), URL path `/api/playtests/v1/batches/` | `"1.0"` | Breaking change to transport fields (`collection_id`, `batch_id`, `clock`, `comment`, `coverage`, receipt shape, or shared limits). Requires a new envelope schema and endpoint path (`/api/playtests/v2/batches/`). |
| **Adapter version** (`adapter`) | `contracts/playtests/registry.json` (`standard-1`), `adapters_builtin/registry.json` (or an external package registry), `contracts/playtests/<adapter>/batch.schema.json`, `PlaytestBuild.adapter` | `standard-1`, `awakening-1`..`8`, `laneheroes-1` | Any change to a game's event types, allowed actions, required/optional event `data` fields, or cross-batch invariants. |
| **Ruleset** (`ruleset`) | `PlaytestBuild.ruleset` and `run_started`/`capture_started.data.ruleset` | `standard-1`, `alignment-1`..`13`, `prototype-1` | Game balance or rule changes that alter player behavior while keeping the same event schema. Builds with different rulesets stay separate so rounds are not mixed into one cohort. |
| **Summary version** (`SUMMARY_VERSION`) | `adapters_builtin/<module>.py` (or an external module) and `PlaytestRun.summary_version` | `<adapter>:<integer>`, e.g. `awakening-6:4`, `laneheroes-1:3` | Change to derived metrics or JSON shape of `PlaytestRun.summary`. Never alters raw events or wire compatibility; rebuild existing summaries with `manage.py rebuild_playtest_summaries --apply`. |

Incremental fold compatibility additionally uses `STATE_VERSION` (default `1`); it changes no wire fields. A mismatch in state or summary version invalidates resumable state. Ingestion replays small runs within its request budget and marks larger summaries pending a maintenance rebuild. See [Adding an adapter](adding-an-adapter.md#optional-incremental-interface).

The Python adapter API is versioned separately by `apps.playtests.adapter_api.ADAPTER_API_VERSION` (currently `1`). Every registry entry declares `api_version`; unsupported versions fail startup as `playtests.E011`. This is a server plug-in compatibility boundary and changes no client fields or endpoint.

## Compatibility rules

- **Closed schemas:** Every envelope and adapter schema sets `unevaluatedProperties: false` (or `additionalProperties: false`). Unknown fields are rejected with `422 schema_invalid`, never silently ignored.
- **Strict JSON:** Duplicate keys, non-finite numbers (`NaN`, `Infinity`), invalid UTF-8 and lone surrogate strings (including object keys), bodies above `64 KiB`, and JSON depth above `12` are rejected before persistence.
- **Build/adapter/ruleset pinning:** Each `PlaytestBuild` immutably binds one `adapter` and one `ruleset` permitted by that adapter in its package registry. A batch targeting a round whose build uses a different adapter is rejected with `404 collection_unavailable`; the adapter may expose `ruleset_of(event) -> str | None` to pin observed rulesets to the build. A mismatched returned ruleset is rejected with `422 unsupported_version`. The default (no hook, as in the starter) is no event-level ruleset pinning; build adapter and declared ruleset validation always apply. Awakening and Lane Heroes implement the hook for `run_started`/`capture_started`.
- **Wire compatibility:** Existing valid fixtures for every registered adapter must remain valid and retain their semantics. Removing an adapter is only permitted after all rounds using it have closed, their 7-day late upload windows have elapsed, and their 6-month retained runs have been purged.

The built-in catalog can be extended with trusted operator-supplied registry paths or modules in `PLAYTESTS_ADAPTER_REGISTRIES`; duplicate adapter IDs fail startup. See [external registries](adding-an-adapter.md#external-registries). Registry additions do not change the wire envelope or its limits.

## Registry statuses and deprecation policy

`adapters_builtin/registry.json` and external package registries publish adapter lifecycle statuses. The core `contracts/playtests/registry.json` contains `standard-1`, envelope metadata and the legacy default. Awakening and Lane Heroes are optional [reference packages](reference-adapters.md). Unknown status values fail registry loading. `descriptor()` remains available for historical reads and replay; live upload validation rejects retired adapters. `validate_bytes(..., allow_retired=True)` is reserved for historical fixtures and explicit imports of unexpired historical runs; `validate.py --self-test` uses this path for every historical batch and stream, so retirement preserves contract evidence. Ordinary CLI file validation and ingestion keep the rejecting default. Builds have no adapter or ruleset defaults: operators select an active adapter explicitly. The import command uses the model's explicit `save(importing=True)` path to reconstruct historical builds:

| Status | Meaning | New builds / rounds | Existing rounds & queued batches |
|---|---|---|---|
| `active` | Current recommended contract for a game. | Allowed. | Accepted normally. |
| `deprecated` | Superseded by a newer adapter version. Still supported for existing builds, queued offline batches, and historical review. | New builds are refused in models, admin and forms. Existing builds can still receive rounds; the explicit configuration import may recreate historical builds. | Accepted normally with identical wire semantics. |
| `retired` | No longer accepted by the receiver. | New builds disallowed; explicit historical import allowed. Historical review and rebuild remain available. | Rejected with `422 unsupported_version`. Only set after every round on that adapter has passed its upload window and 6-month retention purge. |

### Current adapter catalog

Matches [adapters_builtin/registry.json](../adapters_builtin/registry.json):

| Adapter | Rulesets | Schema | Status |
|---|---|---|---|
| `awakening-1` | `alignment-1`, `alignment-2` | `contracts/playtests/v1/batch.schema.json` | `deprecated` (legacy default) |
| `awakening-2` | `alignment-3` | `contracts/playtests/awakening-2/batch.schema.json` | `deprecated` |
| `awakening-3` | `alignment-3`, `alignment-4` | `contracts/playtests/awakening-3/batch.schema.json` | `deprecated` |
| `awakening-4` | `alignment-5` | `contracts/playtests/awakening-4/batch.schema.json` | `deprecated` |
| `awakening-5` | `alignment-6` | `contracts/playtests/awakening-5/batch.schema.json` | `deprecated` |
| `awakening-6` | `alignment-7` | `contracts/playtests/awakening-6/batch.schema.json` | `active` |
| `awakening-7` | `alignment-8`, `alignment-9` | `contracts/playtests/awakening-7/batch.schema.json` | `active` |
| `awakening-8` | `alignment-10`, `alignment-11`, `alignment-12`, `alignment-13` | `contracts/playtests/awakening-8/batch.schema.json` | `active` |
| `awakening-9` | `alignment-14` | `contracts/playtests/awakening-9/batch.schema.json` | `active` |
| `laneheroes-1` | `prototype-1` | `contracts/playtests/laneheroes-1/batch.schema.json` | `active` |

## Legacy default for omitted `adapter`

Early `awakening-1` clients omitted the top-level `"adapter"` key in their v1.0 batches. To preserve wire compatibility with those clients, `contracts/playtests/registry.json` sets:

```json
"legacy_default": "awakening-1"
```

When a JSON object omits `"adapter"`, `apps/playtests/contract.py` defaults it to `LEGACY_DEFAULT` (`"awakening-1"`), which is marked `deprecated`.

- Passing an explicit invalid or non-string `"adapter"` (such as `""`, `null`, `{}` , `[]`, or `"unknown-1"`) is always rejected with `422 unsupported_version`.
- All new clients and adapters **must** send `"adapter"` explicitly on every batch.
- The legacy fallback will only be removed in a future envelope major version (`2.0`) or after `awakening-1` is retired.

For migrating live *The Awakening of Cthulhu* builds from `gtc-web` to standalone Playtest Lab, see [docs/upgrading-from-gtc-web.md](upgrading-from-gtc-web.md).

## Contract ceilings and operator policy

`contracts/playtests/v1/limits.json` publishes wire ceilings and client queue hints, round windows and retention constants. Server policy defaults live in `apps/playtests/policy_defaults.json`. JSON Schema embeds numeric bounds because `$ref` cannot substitute scalar values; the offline self-test asserts that envelope batch, comment, sequence and clock bounds match that file. Database sequence/comment constraints are captured in migrations, so changing them also requires a migration.

`settings.PLAYTESTS_INGESTION_LIMITS` may tighten wire ceilings and raise or lower operational policy within hard safety bounds. Optional `PlaytestProject.ingestion_limits` overrides rate/budget policy for a single project through operator admin. `apps/playtests/policy.py` rejects unknown keys, non-integers, booleans, zero/negative values and out-of-bound values through startup validation and Django system checks, and validates each runtime policy read. The effective global request ceiling must exceed each project ceiling, the reserved share cannot exceed the project rate, `max_event_bytes <= max_body_bytes` and `page_size <= max_page_size`. `manage.py check --database default` validates saved project overrides after server-policy changes. Different implementation modules must declare unique `SUMMARY_VERSION` values (E011); shared modules may share versions. This deployment policy never expands or rewrites a published schema. Client queue timing, retention and round-window constants are not operator overrides. See [ingestion](ingestion.md#operator-policy) for accepted keys.

## Upgrading a published standalone installation

The v0.9.0-beta migrations published at `82ea436` are immutable. Upgrade an existing
standalone database in place with ordinary Django migrations; do not fake migration
history, delete migration records, copy tables manually, or run the `gtc-web`
configuration importer against it.

1. Stop collection and maintenance workers and back up the complete database. Keep
   the matching application release and configuration with that backup.
2. Deploy the new code, install its locked dependencies, and run `python manage.py
   migrate --noinput` with the same database configuration. Keep `apps.alumni` in
   `INSTALLED_APPS`: it is a migrations-only compatibility app, with no runtime
   models or admin. Removing it makes the published dependency graph unloadable.
3. Run `python manage.py rebuild_playtest_summaries --apply`, followed by the checks
   in [operations](operations.md), then restart collection and maintenance workers.
   Existing build, round and collection UUIDs remain valid; clients keep their
   endpoint and configuration. Deprecated adapters continue accepting uploads.

The forward path first adopts the existing `alumni_studio`, `alumni_project` and
studio-member tables into `registry`'s migration state with
`SeparateDatabaseAndState`. After the playtest foreign key points to the adopted
project and the old model state is removed, Django's `AlterModelTable` renames the
physical tables (including the member through table) and updates inbound foreign
keys. No rows are copied and no primary keys are reassigned. Existing content-type
IDs are relabeled to `registry`, preserving permission grants and admin log
references. The remaining migrations add comment policy/redaction fields, indexes,
incremental state and origin policy, and initialize each run's `last_received_at`
from its latest receipt or its original reception time. `0005` adds the summary
rebuild failure fields and the `PlaytestOperatorPurge` audit table. `0006` redacts
comments stored by v0.9.0-beta with the current rules (emails, phone numbers, URLs
and UUIDs) and keeps each receipt's original payload hash, so a queued retry from an
existing client still receives its original receipt and is not charged twice.
`playtests.0008` backfills each tester’s round-scoped erasure digest in bounded batches, indexes `(round, erasure_hash)` and adds empty project policy overrides; no historical telemetry is removed.
`registry.0003` drops the unused `Studio.owner` and `Studio.members` fields and the
member through table; they never granted access. Raw events, receipts, decisions,
retention deadlines and budget counters remain intact.

Both a fresh install and a populated v0.9.0-beta database use this same graph. The
upgrade regression in `apps/playtests/test_upgrade.py` constructs data through
historical models, migrates to head, checks all original field values and
relationships, and extends an old run through the HTTP batch endpoint on SQLite
and PostgreSQL. Unpublished pre-release development databases that applied the
rewritten initial migrations are outside this release path: recreate a disposable
development database, or restore its published-release backup before upgrading.

For operational rollback, stop the new workers and restore the complete backup
with its matching previous release. Do not run old code against the upgraded
schema or depend on reversing migrations to recover newly collected data.

## Upgrade notes by release

### Upgrading from v0.10.0-beta.2 to v0.10.0-beta.3

Server `0.10.0b3` uses the beta 2 migration graph and stored run summaries. No migration or summary rebuild is required for this upgrade. The standard report adds coverage counts and a separate aggregate download. The existing detailed export remains available.

1. Back up the database and settings. Record the current image, active registries and output of `python manage.py playtest_adapters --check`.
2. Check out `v0.10.0-beta.3` and install the server with `uv sync --frozen` or build the matching image. Include [all required adapters](reference-adapters.md). Run the adapter check against a restored copy and confirm `python manage.py migrate --check` succeeds.
3. Update web and maintenance workers together. Check `/readyz/` and `python manage.py playtest_status --check`. Verify an existing round's label, coverage and review permissions. Use a synthetic round to test uploads.
4. Update [Unity to 0.1.3](../packages/unity/README.md). Keep the same final configuration for an existing round. Players can export retained events and view their deletion ID after restart with sharing off.

Before rolling back, run the previous version's adapter check against a current database copy. A stock beta 2 installation cannot open a database with an `awakening-8` build. Keep a compatible adapter package installed and verify the check before switching workers. Preserve the current data and expiry dates.

### Upgrading from v0.10.0-beta.1 to v0.10.0-beta.2

Apply migration `playtests.0012` (adds the project `maintainer` role). Before reversing `0012`, change or deactivate any `maintainer` memberships. Batch ingestion now pauses with `503 collection_paused` whenever retention maintenance is stale, failed, or overdue; keep the `maintenance` service or scheduled `playtest_maintenance` job running whenever collection is enabled or runs/testers exist. Project-scoped CLI/API `configure` tokens now match the `maintainer` boundary: they can open or resume synthetic `standard-1` rounds and pause any `standard-1` round of their project, while opening or resuming human rounds (`is_test: false`) returns `403 operator_required` and must be done by an operator in the panel or `/admin/`. Update the Unity package to `0.1.2` (tag `v0.10.0-beta.2`) to get `label_status` and `ConfigurationWarning`.

### Upgrading from a reference-enabled installation

The default distribution now contains standard telemetry only. Install the optional reference packages required by existing builds before replacing a server. Follow [reference packages and the read-only upgrade preflight](reference-adapters.md); missing stored adapters stop startup with `playtests.E012`. Migration `0010` adds hash-only, revocable project API credentials.

### Upgrading from v0.9.0-beta

Back up the published installation, retain `apps.alumni` as a migrations-only installed app, run the forward migrations, and rebuild derived summaries. Migration `playtests.0008` backfills/indexes round-scoped tester erasure digests and adds optional project rate/budget overrides editable in admin. Migration `playtests.0009` adds immutable `PlaytestBuild.telemetry_definition` (empty `{}` for existing builds) and `PlaytestRound.is_test` (`False` for existing rounds) without changing existing adapter contracts; do not reverse `0009` after creating `standard-1` builds, as that discards their definitions. Wire ceilings remain fixed; operational policy may be raised or lowered within validated bounds (see [ingestion policy](ingestion.md#operator-policy)). The migrations redact comments stored by v0.9.0-beta and drop the unused `Studio.owner` / `Studio.members` fields. Follow [Upgrading a published standalone installation](#upgrading-a-published-standalone-installation), including the warning for unpublished databases with rewritten initial migrations.
