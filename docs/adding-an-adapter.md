# Adding an Adapter

Playtest Lab separates transport (envelope, idempotency, quotas, retention, authz) from game vocabulary (events, stream invariants, summaries, review panels). Adding a new game or a new contract version requires **no edits to core ingestion, models, migrations, forms, views, or generic templates**.

## How the registry works

`contracts/playtests/registry.json` is the declarative catalog loaded at startup by `apps/playtests/adapters/__init__.py`. Each entry builds an immutable `Adapter` dataclass:

```python
@dataclass(frozen=True)
class FilterField:
    name: str
    label: str
    choices: tuple[tuple[str, str], ...]
    summary_key: str


@dataclass(frozen=True)
class Adapter:
    name: str
    label: str
    module: str | ModuleType
    schema_path: Path
    fixtures_path: Path
    rulesets: tuple[str, ...]
    status: str = "active"
    cohort_template: str = "playtests/adapters/generic/cohort.html"
    run_template: str = "playtests/adapters/generic/run.html"
    timeline_template: str = "playtests/adapters/generic/event.html"
    row_template: str = "playtests/adapters/generic/row.html"
    run_heading_template: str = "playtests/adapters/generic/heading.html"
    filter_fields: tuple[FilterField, ...] = ()
    labels: tuple[str, ...] = ("Observation", "Detail")
```

Lookups use `descriptor(name)` and `get_adapter(name)`. `PlaytestBuild.adapter` and `PlaytestBuild.ruleset` have no database `choices`, so registering a new adapter never triggers a Django migration.

## Worked example (`synthetic-1`)

`SyntheticAdapterTests.test_third_game_ingests_and_renders_with_registration_only` in [apps/playtests/test_architecture.py](../apps/playtests/test_architecture.py) proves the extension boundary end-to-end by registering a third game (`synthetic-1`) without touching core code, templates, or migrations.

### 1. Define the JSON Schema

Create `contracts/playtests/<adapter>/batch.schema.json` composing the shared v1 envelope (`urn:playtest-lab:envelope:1.0`) via `allOf` and closing unknown keys with `"unevaluatedProperties": false`:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "urn:playtest-lab:synthetic-1",
  "allOf": [
    { "$ref": "urn:playtest-lab:envelope:1.0" }
  ],
  "properties": {
    "adapter": { "const": "synthetic-1" },
    "events": {
      "items": {
        "type": "object",
        "required": ["event_id", "sequence", "type", "phase", "clock", "data"],
        "properties": {
          "type": { "const": "ping" }
        }
      }
    }
  },
  "unevaluatedProperties": false
}
```

Do not duplicate UUIDv4 patterns, `clock`, `comment`, or envelope fields—reference `urn:playtest-lab:envelope:1.0#/$defs/...` where needed. Use the neutral `urn:playtest-lab:<adapter>` namespace for `$id`.

### 2. Create fixtures and a manifest

Create `contracts/playtests/<adapter>/fixtures/manifest.json` with at least one valid batch (or stream) and invalid rejection cases:

```json
{
  "valid_batches": ["batch-01.json"],
  "valid_streams": [],
  "invalid_batches": ["invalid-type.json"]
}
```

Both `contracts/playtests/validate.py --self-test` and `AdapterResourceTests` in `apps/playtests/test_architecture.py` auto-discover every adapter in `registry.json` and run all listed `valid_batches`, `valid_streams`, and `invalid_batches`.

### 3. Implement the adapter module

Create `apps/playtests/adapters/<name>.py` exporting five symbols:

```python
from ..errors import ContractViolation

SUMMARY_VERSION = "synthetic-1:1"


def validate_batch(value):
    """Within-batch invariants (event byte caps, monotonic clocks, phase rules)."""
    # Raise ContractViolation("code") for 422, or ContractViolation("code", "too_large") for 413.
    pass


def validate_stream(items, coverage):
    """Cross-batch invariants across [(session_id, event), ...].
    Return True if the run has missing sequences or capture_gap events.
    Raise ContractViolation("content_conflict"|"session_conflict", "conflict") for 409.
    """
    return False


class RunSummary:
    def __init__(self, coverage):
        self.coverage = coverage
        self.count = 0

    def add(self, session_id, event):
        self.count += 1

    def result(self):
        return {
            "events": self.count,
            "outcome": "observed",
            "coverage": self.coverage,
            "complete": False,
        }


def summarize_cohort(reports):
    return {
        "runs": len(reports),
        "testers": len({report["tester_id"] for report in reports}),
    }
```

Rules for adapter modules:

- **No HTTP status codes or Django imports:** Raise `ContractViolation(code, kind)` with `kind` in `("invalid", "conflict", "too_large")`. This keeps the adapter usable by the zero-Django offline validator (`contracts/playtests/validate.py`).
- **Keep summaries JSON-serializable and honest:** Never fabricate unobserved values as zeros; preserve partial coverage and capture gaps explicitly. Store stable IDs, never translated labels, in summaries and state. Put English labels and `gettext`/`gettext_lazy` calls in Django template tags, and resolve IDs when rendering so a run collected in one language can be reviewed in another.
- **Bump `SUMMARY_VERSION` (`<adapter>:<n>`)** whenever the `RunSummary.result()` shape changes so stale persisted summaries are flagged until `rebuild_playtest_summaries --apply` runs.

### Optional incremental interface

The five symbols above are sufficient: an adapter without `StreamValidator` uses full replay on every batch. To opt into incremental ingestion, add `StreamValidator(coverage)` with `feed(items)` and `incomplete() -> bool`, usually by subclassing `apps.playtests.adapters.state.StreamFold`:

```python
from .state import StreamFold

STATE_VERSION = 1


class StreamValidator(StreamFold):
    def feed(self, items):
        # Check new events in ascending sequence order against previously fed state.
        # Keep only attributes needed to validate subsequent batches.
        super().feed(items)  # Shared gap bookkeeping after this layer's checks.


def validate_stream(items, coverage):
    validator = StreamValidator(coverage)
    validator.feed(sorted(items, key=lambda item: item[1]["sequence"]))
    return validator.incomplete()
```

When extending another adapter's validator, run its `feed(items)` before your adapter-specific checks, as `awakening3`–`awakening5` do. Preserve validation/error precedence between full replay and incremental appends. Both the validator and `RunSummary` must hold resumable state in plain attributes: dicts, lists, sets, tuples, `Counter`s and JSON scalars. `RunSummary.add()` continues folding one event at a time; `result()` must not mutate the fold.

`Adapter.state_version` returns `None` for full-replay adapters, otherwise `"<format>:<adapter>:<STATE_VERSION>:<SUMMARY_VERSION>"`. `STATE_VERSION` defaults to `1`; bump it when either fold's attributes or meaning change without a summary version change. `Adapter.start_state(coverage)` creates both folds; `Adapter.resume_state(coverage, stream, summary)` restores them or raises `StateMismatch` for incompatible attributes/encoding.

Ingestion resumes current state only for appends above the stored `last_sequence`. Missing/stale state, unreadable attributes, gap fills, and out-of-order events fall back to full replay and rebuild the state. Changing `SUMMARY_VERSION` also invalidates incremental state. `rebuild_playtest_summaries --apply` upgrades stale summaries and deletes their state so the next batch replays once. Test incremental vs. full-replay equivalence, reordered batches, retries, and a version change; see `apps/playtests/test_ingestion_incremental.py` and [Ingestion internals](ingestion.md).

### 4. Add review templates (optional)

Every adapter uses five template hooks:

- `cohort_template` — rendered inside the round overview (`templates/playtests/_round_content.html`).
- `run_template` — rendered inside the run detail view (`templates/playtests/run.html`).
- `timeline_template` — rendered for each event in `templates/playtests/_timeline.html`.
- `row_template` — emits three `<td>` cells per run row (`labels[0]`, `labels[1]`, and outcome).
- `run_heading_template` — short subtitle below `Run #<id>` in `templates/playtests/run.html`.

You can start with the built-in generic templates under `templates/playtests/adapters/generic/` (the defaults on `Adapter`) and replace only the templates where your game needs custom tables or charts. Wrap all user-facing template text in `{% translate %}` / `{% blocktranslate %}` and register any new `registry.json` filter/column labels in `apps/playtests/forms.py` (`_REGISTRY_STRINGS`) and `locale/es/LC_MESSAGES/django.po`.

### 5. Register in `contracts/playtests/registry.json`

Add your adapter key under `"adapters"`:

```json
"synthetic-1": {
  "label": "Synthetic 1",
  "module": "apps.playtests.adapters.synthetic",
  "schema": "synthetic-1/batch.schema.json",
  "fixtures": "synthetic-1/fixtures/manifest.json",
  "rulesets": ["test-rules"],
  "status": "active",
  "templates": {
    "cohort_template": "playtests/adapters/generic/cohort.html",
    "run_template": "playtests/adapters/generic/run.html",
    "timeline_template": "playtests/adapters/generic/event.html",
    "row_template": "playtests/adapters/generic/row.html",
    "run_heading_template": "playtests/adapters/generic/heading.html"
  },
  "labels": ["Observation", "Detail"],
  "filters": []
}
```

If your adapter adds round filters, each item in `"filters"` needs `name`, `label`, `choices` (list of `[value, label]` pairs; include `["", "All"]` and optionally `["unknown", "Unknown"]`), and `summary_key` (a top-level key in `RunSummary.result()`).

## Adapter PR checklist

- [ ] **Schema:** `contracts/playtests/<adapter>/batch.schema.json` uses `$ref` to `urn:playtest-lab:envelope:1.0`, neutral `$id: urn:playtest-lab:<adapter>`, `"adapter": {"const": "<adapter>"}`, and `"unevaluatedProperties": false`.
- [ ] **Fixtures & manifest:** `contracts/playtests/<adapter>/fixtures/manifest.json` includes valid batches/streams and adversarial invalid cases (no real player data or production IDs).
- [ ] **Adapter module:** `apps/playtests/adapters/<name>.py` defines `SUMMARY_VERSION`, `validate_batch`, `validate_stream`, `RunSummary`, `summarize_cohort`; raises only `ContractViolation` (no HTTP status codes or Django imports).
- [ ] **Templates & i18n:** All 5 template hooks exist and load cleanly; user-facing text is English source wrapped in `{% translate %}`/`{% blocktranslate %}` with Spanish translations compiled via `uv run python scripts/i18n.py compile`.
- [ ] **Registry entry:** Added to `contracts/playtests/registry.json` with accurate `rulesets` and `status: "active"`.
- [ ] **Short README:** `contracts/playtests/<adapter>/README.md` documents adapter ID, rulesets, schema, fixtures, and key events.
- [ ] **Tests:** Contract tests, out-of-order ingestion + idempotency + conflict tests, and private review rendering tests pass.
- [ ] **Verification commands pass:**
  ```bash
  uv run --script contracts/playtests/validate.py --self-test
  DJANGO_DEBUG=true uv run python manage.py makemigrations --check --dry-run
  uv run python manage.py test --noinput
  uv run python scripts/i18n.py check
  uv run ruff check . && uv run ruff format --check .
  ```
