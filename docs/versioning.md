# Versioning and Compatibility

Playtest Lab separates four independent version axes so games can evolve without breaking transport or rewriting stored runs.

## Version axes

| Axis | Where it lives | Current value(s) | When to bump |
|---|---|---|---|
| **Envelope version** (`schema_version`) | `contracts/playtests/v1/envelope.schema.json` (`$id: urn:playtest-lab:envelope:1.0`), URL path `/api/playtests/v1/batches/` | `"1.0"` | Breaking change to transport fields (`collection_id`, `batch_id`, `clock`, `comment`, `coverage`, receipt shape, or shared limits). Requires a new envelope schema and endpoint path (`/api/playtests/v2/batches/`). |
| **Adapter version** (`adapter`) | `contracts/playtests/registry.json`, `contracts/playtests/<adapter>/batch.schema.json`, `PlaytestBuild.adapter` | `awakening-1`..`6`, `laneheroes-1` | Any change to a game's event types, allowed actions, required/optional event `data` fields, or cross-batch invariants. |
| **Ruleset** (`ruleset`) | `PlaytestBuild.ruleset` and `run_started`/`capture_started.data.ruleset` | `alignment-1`..`7`, `prototype-1` | Game balance or rule changes that alter player behavior while keeping the same event schema. Builds with different rulesets stay separate so rounds are not mixed into one cohort. |
| **Summary version** (`SUMMARY_VERSION`) | `apps/playtests/adapters/<module>.py` and `PlaytestRun.summary_version` | `<adapter>:<integer>`, e.g. `awakening-6:3`, `laneheroes-1:3` | Change to derived metrics or JSON shape of `PlaytestRun.summary`. Never alters raw events or wire compatibility; rebuild existing summaries with `manage.py rebuild_playtest_summaries --apply`. |

Incremental fold compatibility additionally uses `STATE_VERSION` (default `1`); it changes no wire fields. A mismatch in state or summary version triggers one full replay. See [Adding an adapter](adding-an-adapter.md#optional-incremental-interface).

## Compatibility rules

- **Closed schemas:** Every envelope and adapter schema sets `unevaluatedProperties: false` (or `additionalProperties: false`). Unknown fields are rejected with `422 schema_invalid`, never silently ignored.
- **Strict JSON:** Duplicate keys, non-finite numbers (`NaN`, `Infinity`), invalid UTF-8 and lone surrogate strings (including object keys), bodies above `64 KiB`, and JSON depth above `12` are rejected before persistence.
- **Build/adapter/ruleset pinning:** Each `PlaytestBuild` immutably binds one `adapter` and one `ruleset` permitted by that adapter in `contracts/playtests/registry.json`. A batch targeting a round whose build uses a different adapter is rejected with `404 collection_unavailable`; a `run_started`/`capture_started` event with a mismatched `ruleset` is rejected with `422 unsupported_version`.
- **Wire compatibility:** Existing valid fixtures for every registered adapter must remain valid and retain their semantics. Removing an adapter is only permitted after all rounds using it have closed, their 7-day late upload windows have elapsed, and their 6-month retained runs have been purged.

## Registry statuses and deprecation policy

`contracts/playtests/registry.json` publishes the lifecycle status of every adapter. Unknown status values fail registry loading. `descriptor()` remains available for historical reads and replay; upload validation and ingestion independently reject retired adapters. Builds have no adapter or ruleset defaults: operators select an active adapter explicitly. The import command uses the model's explicit `save(importing=True)` path to reconstruct historical builds:

| Status | Meaning | New builds / rounds | Existing rounds & queued batches |
|---|---|---|---|
| `active` | Current recommended contract for a game. | Allowed. | Accepted normally. |
| `deprecated` | Superseded by a newer adapter version. Still supported for existing builds, queued offline batches, and historical review. | New builds are refused in models, admin and forms. Existing builds can still receive rounds; the explicit configuration import may recreate historical builds. | Accepted normally with identical wire semantics. |
| `retired` | No longer accepted by the receiver. | New builds disallowed; explicit historical import allowed. Historical review and rebuild remain available. | Rejected with `422 unsupported_version`. Only set after every round on that adapter has passed its upload window and 6-month retention purge. |

### Current adapter catalog

Matches [contracts/playtests/registry.json](../contracts/playtests/registry.json):

| Adapter | Rulesets | Schema | Status |
|---|---|---|---|
| `awakening-1` | `alignment-1`, `alignment-2` | `contracts/playtests/v1/batch.schema.json` | `deprecated` (legacy default) |
| `awakening-2` | `alignment-3` | `contracts/playtests/awakening-2/batch.schema.json` | `deprecated` |
| `awakening-3` | `alignment-3`, `alignment-4` | `contracts/playtests/awakening-3/batch.schema.json` | `deprecated` |
| `awakening-4` | `alignment-5` | `contracts/playtests/awakening-4/batch.schema.json` | `deprecated` |
| `awakening-5` | `alignment-6` | `contracts/playtests/awakening-5/batch.schema.json` | `deprecated` |
| `awakening-6` | `alignment-7` | `contracts/playtests/awakening-6/batch.schema.json` | `active` |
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

`contracts/playtests/v1/limits.json` publishes wire ceilings and the default server policy ceilings. JSON Schema embeds numeric bounds because `$ref` cannot substitute scalar values; the offline self-test asserts that envelope batch, comment, sequence and clock bounds match that file. Database sequence/comment constraints are captured in migrations, so changing them also requires a migration.

`settings.PLAYTESTS_INGESTION_LIMITS` may tighten supported ceilings only. `apps/playtests/policy.py` rejects unknown keys, non-integers, booleans, zero/negative values and increases through Django system checks, and validates each runtime policy read. This deployment policy never expands or rewrites a published schema. Client queue timing, retention and round-window constants are not operator overrides. See [ingestion](ingestion.md#operator-policy) for accepted keys.
