# Adding an adapter

A new game needs a schema, an adapter module, fixtures, and a catalog entry. Core ingestion, models, migrations, forms, views, template tags and shared templates need no edits. Game-specific template filters live in a module the adapter names in `TEMPLATE_LIBRARY` (see [presentation](#optional-presentation-and-localization)); custom presentation templates are optional.

## Start from executable files

Copy these files and rename `starter-1` and its module path throughout:

- `contracts/playtests/starter/batch.schema.json`
- `contracts/playtests/starter/batch.json` (synthetic batch)
- `contracts/playtests/starter/manifest.json`
- `apps/playtests/adapters/starter.py`

The starter is intentionally absent from the production catalog. `StarterAdapterTests` registers those actual files temporarily and exercises schema rejection, HTTP ingestion and all built-in generic review templates. Run it with:

```bash
DJANGO_DEBUG=true uv run python manage.py test apps.playtests.test_round2.StarterAdapterTests
```

The schema composes `urn:playtest-lab:envelope:1.0` and its `$defs/event`; it closes the envelope, event, clock and data objects. UUIDs, sequence bounds and clock fields come from the shared definitions. The `ping` event requires `phase: "test"` and empty `data`; identity fields at every level are rejected. For real game events, replace the empty data object with explicit properties, required fields, enums and bounds, keeping it closed. Never replace it with an unconstrained object.

The module checks event size, duplicate IDs, ordered sequences, clock partitions and monotonic clocks within a batch. Its stream validator checks ordering and session clocks across batches and records gaps. Add the game's phase/session/terminal invariants in this module, raising `ContractViolation(code, kind)` (`invalid`, `conflict`, or `too_large`), with no Django imports or HTTP status codes.

## Register the adapter

Add an entry to `contracts/playtests/registry.json` under `adapters`:

```json
"starter-1": {
  "label": "Starter 1",
  "module": "apps.playtests.adapters.starter",
  "schema": "starter/batch.schema.json",
  "fixtures": "starter/manifest.json",
  "rulesets": ["test-rules"],
  "status": "active",
  "templates": {},
  "labels": ["Observation", "Detail"],
  "filters": []
}
```

Use a game-specific label and unique adapter identifier for a real integration. The registry validates `active`, `deprecated` and `retired` at load. New builds require an active adapter and an explicit ruleset; see [versioning](versioning.md).

Add valid batches and adversarial invalid batches to the manifest. The offline self-test (`contracts/playtests/validate.py --self-test`) discovers every registered adapter and reads these manifest keys:

| Key | Content | Check |
| --- | --- | --- |
| `valid_batches` | batch files | accepted |
| `invalid_batches`, `not_batches` | batch files | rejected |
| `synthetic_stream`, `engine_stream`, `ordered_stream` | one list of batch files | stream check |
| `partial_streams`, `engine_streams` | list of `{"batches": [...]}` entries | stream check per entry |
| `valid_streams` | files holding a JSON array of batches | each batch accepted, then stream check |

The stream check groups events by run and coverage, drops identical retried events as ingestion does, runs the adapter's `validate_stream`, and requires `has_gaps` exactly when the stream carries a `capture_gap` event. Game-specific value checks (for example known totals of a reference run) go in an optional `check_fixtures(manifest, folder, validate_file)` function in the adapter module; it returns the number of rejected cases it verified, or `None` when the manifest does not apply. `awakening.check_fixtures` is the example. No game is named in `validate.py`. Include rejection cases for identity fields at envelope/event/data levels, invalid UUIDs and clocks, negative sequences, unknown enums, duplicated events and cross-batch conflicts. Keep existing accepted and rejected fixtures unchanged.

## Summary and incremental interfaces

Every module exports `SUMMARY_VERSION`, `validate_batch`, `validate_stream`, `RunSummary` and `summarize_cohort`. `RunSummary(coverage).add(session_id, event)` receives a **string client session UUID**, independent of ingestion, import or rebuild. `result()` returns JSON-serializable observations. The starter returns only `events` and `coverage`; shared templates tolerate omitted outcome, timing and gap metrics.

Keep stable IDs in persisted summaries and resolve translated labels during rendering. Bump `SUMMARY_VERSION` whenever the summary shape or semantics change. Run `rebuild_playtest_summaries --apply` to refresh summaries, `has_gaps` and resumable state together.

### Optional incremental interface

An adapter without `StreamValidator` uses full replay. To opt in, expose `StreamValidator(coverage)` with `feed(items)` and `incomplete() -> bool`; see the starter's subclass of `adapters.state.StreamFold`. Feed ascending events after the stored prefix, validate before updating the fold, and use bounded attributes. In inherited validators, run parent checks first to preserve error precedence. The summary's `add()` and `result()` must also do bounded work; `result()` must not mutate state.

Both folds store plain attributes containing dicts, lists, sets, tuples, `Counter`s and JSON scalars. Bound every collection by a small schema domain or an explicit sample cap. Retain exact counters separately from display samples, and publish sample coverage/truncation. Detailed histories belong in the paginated event timeline/export. Bump `STATE_VERSION` (default `1`) when fold attributes or meaning change independently of the summary.

`Adapter.state_version` is `<format>:<adapter>:<STATE_VERSION>:<SUMMARY_VERSION>`, or `None` for full replay. Missing, stale or unreadable state and out-of-order events invoke the same full replay (`apps/playtests/replay.py`) used by import and rebuild. Inside a request that replay is bounded to `MAX_INLINE_REPLAY_EVENTS` stored events; longer runs are marked pending and caught up by `rebuild_playtest_summaries` (see [bounded replay](ingestion.md#bounded-replay)). A full-replay-only adapter replays on every batch after a run's first, so its long runs stay pending until the next rebuild: implement the incremental interface for games with long runs. Current rebuilds persist fresh state. Test replay equivalence, gaps, retries, version changes and maximum-length serialized size.

## Optional presentation and localization

Five registry template hooks default to `templates/playtests/adapters/generic/`:

- `cohort_template`: round overview.
- `run_template`: run observations.
- `timeline_template`: one raw event.
- `row_template`: three table cells for the two adapter columns and outcome.
- `run_heading_template`: run subtitle.

Keep presentation optional; do not assume another game's summary fields exist. A filter entry contains `name`, `label`, `choices` (`[value, label]` pairs), and a top-level `summary_key`. Shared forms build filters from this metadata.

Template filters for a game live with its adapter, not in the core app. Put a `django.template.Library` named `register` in a module (Awakening: `apps/playtests/adapters/awakening_tags.py`; Lane Heroes: `laneheroes_tags.py`) and declare its dotted path in the adapter module:

```python
TEMPLATE_LIBRARY = "apps.playtests.adapters.mygame_tags"
```

Templates load every registered adapter's filters with `{% load adapter_tags %}`. Prefix filter names with the game (`lane_event_label`); a name defined by two libraries raises `ImproperlyConfigured` when templates first load the library. An adapter shipped in its own Django app may instead keep a regular `templatetags/` package in that app.

`scripts/i18n.py` extracts registry labels, filter labels and choice labels directly. No registration in `forms.py` is needed. Wrap English template text in Django translation tags and Python UI text in gettext. Add Spanish translations for newly extracted messages to `locale/es/LC_MESSAGES/django.po`, then compile and check.

## Verification

```bash
uv run --script contracts/playtests/validate.py --self-test
DJANGO_DEBUG=true uv run python manage.py makemigrations --check --dry-run
uv run python manage.py test --noinput
uv run python scripts/i18n.py compile
uv run python scripts/i18n.py check
uv run ruff check .
uv run ruff format --check .
```

Include a short contract README and tests for closed schemas, stream invariants, HTTP idempotency/conflicts, generic review rendering, and full-replay/rebuild equivalence. PostgreSQL must run the concurrency suite with zero skips before merge.
