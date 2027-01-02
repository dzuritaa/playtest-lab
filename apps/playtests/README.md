# Playtest Lab Django App

This app implements ingestion, contract validation, adapter registration, private review views, retention purge, and operational diagnostics for Playtest Lab.

## Documentation

- [Architecture](../../docs/architecture.md) — module map, request flows, adapter registry, data model, retention lifecycle, privacy boundaries, and security model.
- [Ingestion internals](../../docs/ingestion.md) — lock hierarchy, incremental validation and summary updates, and concurrency guarantees.
- [Operations](../../docs/operations.md) — environment variables, Docker and non-Docker deployment, scheduled purge, readiness checks, backups, and troubleshooting.
- [Adding an adapter](../../docs/adding-an-adapter.md) — registering a new game or contract version without touching core code, templates, or migrations.
- [Versioning](../../docs/versioning.md) — envelope vs. adapter versions, deprecation statuses, and optional external legacy defaults.
