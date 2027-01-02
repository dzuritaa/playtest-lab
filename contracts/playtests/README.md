# Playtest Lab Telemetry Contracts

This directory holds the JSON Schema 2020-12 wire contracts, shared limits, adapter catalog, offline validator, and test fixtures for `POST /api/playtests/v1/batches/`.

## Layout

- [v1/envelope.schema.json](v1/envelope.schema.json) — shared transport envelope (`schema_version = "1.0"`, `$id: urn:playtest-lab:envelope:1.0`).
- [v1/limits.json](v1/limits.json) — wire payload/batch/run ceilings, queue hints, round-window and retention constants shared by the validator, receiver and models. Server rate/budget/review defaults live separately in [policy_defaults.json](../../apps/playtests/policy_defaults.json); operator and project policy never changes schema ceilings.
- [registry.json](registry.json) — core adapter catalog (`standard-1`) and envelope metadata.
- [standard-1/](standard-1/) — core configurable adapter: schema, manifest and standard/rejected fixtures used by the default self-test.
- [label-1/](label-1/) — data-label schema fixtures and synthetic export verification fixtures.
- [starter/](starter/) — executable ping schema, batch and manifest for new adapters; not registered in production.
- [validate.py](validate.py) — zero-Django offline validator sharing runtime validation logic from `playtest_lab/contract.py`.
- [verify_export.py](verify_export.py) — standalone offline verifier for player-exported records against a data label.

External registries extend the catalog without repository edits; see [adding an adapter](../../docs/adding-an-adapter.md#external-registries). Historical Awakening and Lane Heroes reference contracts live in the separate `playtest-lab-reference-adapters` repository.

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
