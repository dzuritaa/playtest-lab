# Playtest Lab Telemetry Contracts

This directory holds the JSON Schema 2020-12 wire contracts, shared limits, adapter catalog, offline validator, and test fixtures for `POST /api/playtests/v1/batches/`.

## Layout

- [v1/envelope.schema.json](v1/envelope.schema.json) — shared transport envelope (`schema_version = "1.0"`, `$id: urn:playtest-lab:envelope:1.0`).
- [v1/limits.json](v1/limits.json) — wire payload/batch/run ceilings, queue hints, round-window and retention constants shared by the validator, receiver and models. Server rate/budget/review defaults live separately in [policy_defaults.json](../../apps/playtests/policy_defaults.json); operator and project policy never changes schema ceilings.
- [registry.json](registry.json) — core envelope metadata and the legacy default.
- [adapters_builtin/registry.json](../../adapters_builtin/registry.json) — reference-game catalog mapping adapter IDs to schemas, fixtures, rulesets, lifecycle statuses, review templates, and filters. Built-in and external packages use the same registry loader.
- [v1/](v1/), [awakening-2/](awakening-2/) through [awakening-6/](awakening-6/), [laneheroes-1/](laneheroes-1/) — per-adapter schemas referencing the shared envelope and their fixture corpora.
- [standard-1/](standard-1/) — core configurable adapter: schema, manifest and standard/rejected fixtures used by the default self-test.
- [starter/](starter/) — executable ping schema, batch and manifest for new adapters; not registered in production.
- [validate.py](validate.py) — zero-Django offline validator sharing runtime validation logic from `apps/playtests/contract.py`.
- [evidence/](evidence/README.md) — historical validation evidence produced inside `gtc-web` (excluded from Docker images).

`v1/` has two historical roles: shared envelope/limits and the original `awakening-1` schema/fixtures. Later game versions live in their own adapter directories; a future envelope major can separate the original schema without moving published resources.

External registries extend the catalog without repository edits; see [adding an adapter](../../docs/adding-an-adapter.md#external-registries).

## Offline validation

Run from the repository root:

```bash
uv run --script contracts/playtests/validate.py --self-test
uv run --script contracts/playtests/validate.py --json contracts/playtests/standard-1/batch.json
```

## Documentation

- [Versioning and compatibility](../../docs/versioning.md)
- [Adding an adapter](../../docs/adding-an-adapter.md)
- [Architecture](../../docs/architecture.md)
- [Historical phase 1 specification (Spanish, `gtc-web`)](../../docs/history/contract-phase-1.md)
