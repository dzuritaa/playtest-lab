# Playtest Lab Telemetry Contracts

This directory holds the JSON Schema 2020-12 wire contracts, shared limits, adapter catalog, offline validator, and test fixtures for `POST /api/playtests/v1/batches/`.

## Layout

- [v1/envelope.schema.json](v1/envelope.schema.json) — shared transport envelope (`schema_version = "1.0"`, `$id: urn:playtest-lab:envelope:1.0`).
- [v1/limits.json](v1/limits.json) — payload, batch, rate, quota, round-window, and retention constants shared by the validator, receiver, and models.
- [registry.json](registry.json) — adapter catalog mapping adapter IDs to schemas, fixtures, rulesets, lifecycle statuses, review templates, and filters.
- [v1/](v1/), [awakening-2/](awakening-2/) through [awakening-6/](awakening-6/), [laneheroes-1/](laneheroes-1/) — per-adapter schemas referencing the shared envelope and their fixture corpora.
- [validate.py](validate.py) — zero-Django offline validator sharing runtime validation logic from `apps/playtests/contract.py`.
- [evidence/](evidence/README.md) — historical validation evidence produced inside `gtc-web` (excluded from Docker images).

## Offline validation

Run from the repository root:

```bash
uv run --script contracts/playtests/validate.py --self-test
uv run --script contracts/playtests/validate.py --json contracts/playtests/v1/fixtures/new-run.json
```

## Documentation

- [Versioning and compatibility](../../docs/versioning.md)
- [Adding an adapter](../../docs/adding-an-adapter.md)
- [Architecture](../../docs/architecture.md)
- [Historical phase 1 specification (Spanish, `gtc-web`)](../../docs/history/contract-phase-1.md)
