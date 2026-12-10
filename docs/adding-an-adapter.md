# Adding an adapter

For normal indie integrations, start with [standard telemetry](standard-telemetry.md). Checkpoints, bounded custom properties and generic reports can be configured in the panel without a Python adapter. This guide covers advanced game-specific validation and reporting.

A new game needs a schema, an adapter module, fixtures, and a catalog entry. Core ingestion, models, migrations, forms, views, template tags and shared templates need no edits. Game-specific template filters live in a module the adapter names in `TEMPLATE_LIBRARY` (see [presentation](#optional-presentation-and-localization)); custom presentation templates are optional.

## Start from executable files

Copy these files and rename `starter-1` and its module path throughout:

- `contracts/playtests/starter/batch.schema.json`
- `contracts/playtests/starter/batch.json` (synthetic batch)
- `contracts/playtests/starter/manifest.json`
- `apps/playtests/adapters/starter.py`

The starter is intentionally absent from the production catalog. `StarterAdapterTests` registers those actual files temporarily and exercises schema rejection, HTTP ingestion and all built-in generic review templates. Run it with:

```bash
DJANGO_DEBUG=true uv run python manage.py test apps.playtests.test_contract_regressions.StarterAdapterTests
```

The schema composes `urn:playtest-lab:envelope:1.0` and its `$defs/event`; it closes the envelope, event, clock and data objects. UUIDs, sequence bounds and clock fields come from the shared definitions. The `ping` event requires `phase: "test"` and empty `data`; identity fields at every level are rejected. For real game events, replace the empty data object with explicit properties, required fields, enums and bounds, keeping it closed. Never replace it with an unconstrained object.

Import shared helpers only from `apps.playtests.adapter_api`: `ContractViolation`, `StreamFold`, `LIMITS`, `CLOCK_PARTS`, `compact`, and bounded sample helpers `record`/`coverage`. `ADAPTER_API_VERSION = 1` versions this Python interface independently of the wire schema. The facade defines the required `AdapterModule` Protocol; registry entries must declare `"api_version": 1`. An unsupported or missing version fails `playtests.E011`.

The module checks event size, duplicate IDs, ordered sequences, clock partitions and monotonic clocks within a batch. Its stream validator checks ordering and session clocks across batches and records gaps. Add the game's phase/session/terminal invariants in this module, raising `ContractViolation(code, kind)` (`invalid`, `conflict`, or `too_large`), with no Django imports or HTTP status codes.

## Register the adapter

Add an entry under `adapters` in your package registry. The reference games use `adapters_builtin/registry.json` through the same registry loader:

```json
"starter-1": {
  "label": "Starter 1",
  "api_version": 1,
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

### External registries

Install your Python adapter package in the server environment (or add its directory to `PYTHONPATH`). Keep its registry, schemas and fixtures outside this repository. Set the Django setting to a list of JSON paths or importable registry modules:

```python
PLAYTESTS_ADAPTER_REGISTRIES = ["/opt/games/mygame/registry.json", "other_game.registry"]
```

A registry module exports `REGISTRY_PATH = "registry.json"`, relative to that module's directory. A JSON registry contains `{"envelope_version": "1.0", "django_app": "mygame.apps.MyGameConfig", "adapters": {...}}` (`django_app` is optional) using the entry format above. Schema and fixture paths resolve relative to its JSON file. The adapter `module` must be importable. Registries merge with the standard core catalog; reference packages are opt-in. duplicate IDs, including duplicates between external registries, fail loading and produce system check `playtests.E011`. These are trusted operator resources and may load Python code; request payloads never select module paths. Restart workers after changing registries.

The standalone tools require no Django setup. Pass each external registry explicitly with repeatable `--registry` options, using the same list as the server:

```bash
PYTHONPATH=/opt/games uv run python contracts/playtests/validate.py --registry /opt/games/mygame/registry.json --self-test
PYTHONPATH=/opt/games uv run python scripts/i18n.py --registry /opt/games/mygame/registry.json extract
PYTHONPATH=/opt/games uv run python scripts/i18n.py --registry /opt/games/mygame/registry.json check
```

Extraction includes registry metadata and Python/HTML translation strings beneath each external registry directory. If the package ships templates or translations, declare its app module or AppConfig path in the registry-level `django_app`. Settings add it to `INSTALLED_APPS` and its existing `<app>/locale/` directory to `LOCALE_PATHS` from `PLAYTESTS_ADAPTER_REGISTRIES`, without editing settings. Built-in games declare `django_app: adapters_builtin` through the same mechanism. E011 rejects invalid or missing app/locale resources; restart workers after changes. With `APP_DIRS=True`, place templates under `<package>/templates/<package>/` and use that namespace in registry template paths. A plain adapter can use the core generic templates without being a Django app.

`manage.py check` and WSGI startup eagerly import every registered module, check its required Protocol attributes and summary fold, require non-empty rulesets, compile its Draft 2020-12 schema, read its fixture manifest, import and combine its template libraries, and resolve all five declared templates. Failures produce `playtests.E011`; WSGI refuses startup with `ImproperlyConfigured`. Run the offline fixture self-test as well: startup resource validation does not replace behavioral fixture checks.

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

### Optional ruleset pinning

Export `ruleset_of(event) -> str | None` when events carry an observed ruleset. Return `None` for events that do not declare one. Every non-None result must equal the build's immutable ruleset, otherwise ingestion returns `422 unsupported_version`. Reject missing or malformed required values with `ContractViolation` and require them in the closed schema. Include malformed first/start events in invalid fixtures and HTTP tests. The core assigns no meaning to game event names.

The default is **no event-level pinning** when the hook is absent. The executable starter uses this default because `ping` contains no ruleset. The build must still declare one of the registry entry's permitted `rulesets`. Awakening and Lane Heroes expose the hook for their start/capture events; inherited adapter modules must re-export it.

Keep stable IDs in persisted summaries and resolve translated labels during rendering. Bump `SUMMARY_VERSION` whenever the summary shape or semantics change. Versions must be unique across different implementation modules; E011 rejects collisions, including between external adapters. Use a module-qualified value such as `mygame-1:2`. Adapter IDs sharing the exact same module may share its version (as `awakening-1`/`awakening-2` do). This keeps rebuild selection indexed and join-free. Run `rebuild_playtest_summaries --apply` to refresh summaries, `has_gaps` and resumable state together.

### Optional incremental interface

An adapter without `StreamValidator` uses full replay. To opt in, expose `StreamValidator(coverage)` with `feed(items)` and `incomplete() -> bool`; see the starter's subclass of `adapter_api.StreamFold`. Feed ascending events after the stored prefix, validate before updating the fold, and use bounded attributes. In inherited validators, run parent checks first to preserve error precedence. The summary's `add()` and `result()` must also do bounded work; `result()` must not mutate state.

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

Template filters for a game live with its adapter, not in the core app. Put a `django.template.Library` named `register` in a module (Awakening: `adapters_builtin/awakening_tags.py`; Lane Heroes: `laneheroes_tags.py`) and declare its dotted path in the adapter module:

```python
TEMPLATE_LIBRARY = "mygame.tags"
```

Templates load every registered adapter's filters with `{% load adapter_tags %}`. Names are automatically prefixed with the library module path, replacing dots with double underscores: a local `label` filter in `mygame.tags` becomes `mygame__tags__label`. Tags use the same namespace. Local names from different libraries never overwrite each other or Django's unprefixed filters. Reusing a library across adapter versions registers it once; ambiguous prefixed names raise `ImproperlyConfigured`. An adapter shipped in its own Django app may instead keep a regular `templatetags/` package in that app.

`scripts/i18n.py` extracts registry labels, filter labels and choice labels directly. No registration in `forms.py` is needed. Wrap English template text in Django translation tags and Python UI text in gettext. Built-in/core messages use `locale/es/LC_MESSAGES/django.po`. External authors must ship their own app `locale/` directory rather than edit the core catalog. External packages keep their Spanish `.po`/compiled `.mo` catalogs in their own declared Django app at `<app>/locale/es/LC_MESSAGES/django.*`; compile them when packaging. Django merges installed-app catalogs and the discovered locale paths at runtime. The repository i18n check covers the core catalog; run external extraction and your package catalog checks separately.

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
