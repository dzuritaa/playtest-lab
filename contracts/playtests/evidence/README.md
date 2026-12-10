# Historical Validation Evidence (`gtc-web`)

This directory contains synthetic validation artifacts produced while Playtest Lab was developed and tested inside `gtc-web` (phases E1–E6). All records are synthetic test outputs—no real player data or production credentials are stored here.

- **Purpose:** Traceable evidence of contract validation, receiver idempotency, review UI rendering, local load/quota measurements, and restore/purge rehearsals. Some test fixtures here (such as `phase-4/awakening-streams.json`) are also replayed by the standalone Django test suite (`apps/playtests/test_review.py` and `apps/playtests/test_awakening_adapter.py`).
- **Not shipped in Docker:** `.dockerignore` excludes `contracts/playtests/evidence` so runtime container images stay small and clean.
- **Not runnable as-is in standalone Playtest Lab:** Helper probe scripts under `phase-6/` reference the old `gtc-web` settings (`config.settings.ci`/`test`) and are preserved for historical reference only. For current testing and operations commands, see [docs/operations.md](../../../docs/operations.md) and [CONTRIBUTING.md](../../../CONTRIBUTING.md).

## Contents

| Path | Phase | What it contains |
|---|---|---|
| [awakening-probe.json](awakening-probe.json), [probe_awakening.gd](probe_awakening.gd), [validation-results.json](validation-results.json) | Phase 1 | Headless Godot probe script and synthetic replay output used to size the v1 contract and verify resource accounting. |
| [phase-2/](phase-2/) | Phase 2 | Configuration models, admin permissions, and migration smoke outputs (`migration-smoke.json`, `validation-results.json`). |
| [phase-3/](phase-3/) | Phase 3 | Durable receiver HTTP smoke, PostgreSQL migration smoke, and concurrency/idempotency verification results. |
| [phase-4/](phase-4/) | Phase 4 | Synthetic *The Awakening of Cthulhu* command streams (`awakening-streams.json`), consent UI screenshot, native HTTP and local HTTPS/Web export checks, and test logs. |
| [phase-5/](phase-5/) | Phase 5 | Private review UI browser automation script (`review-browser.mjs`), desktop/mobile screenshots, contrast audit, SQL audit, and known-cohort checks. |
| [phase-6/](phase-6/) | Phase 6 | Local operational rehearsal outputs (9-client load test, 500k-event quota edge, purge capacity, `pg_dump`/`pg_restore` quarantine rehearsal, and the original Spanish probe notes in [phase-6/README.md](phase-6/README.md)). |
