# Changelog

All notable changes to Playtest Lab are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (pre-1.0 beta).

## [Unreleased]

### Added
- **Pluggable adapter core:** Typed `Adapter` and `FilterField` registry driven by `contracts/playtests/registry.json`, shared `v1/envelope.schema.json` (`urn:playtest-lab:envelope:1.0`) composed via `$ref`, built-in generic templates, and a synthetic third-adapter boundary test proving zero core/template/migration edits.
- **Privacy & comment controls:** Conservative contact redaction (emails, phone numbers, URLs, UUIDs) before storing free-text comments (`apps/playtests/comments.py`), per-round `comments_enabled` toggle, and uniform `@private` headers across HTML and JSON routes.
- **Platform hardening & deployment:** Fail-closed production settings (`DJANGO_DEBUG=false`, strong `DJANGO_SECRET_KEY` enforcement, HTTPS/HSTS/cookie defaults), wired `PlaytestPrivacyFilter` on Django and Gunicorn HTTP loggers, multi-stage non-root `Dockerfile` pinned to `uv.lock`, `.dockerignore`, Compose `migrate` and hourly `maintenance` purge services, and `deploy/` Nginx proxy + backup/restore runbook.
- **CI pipeline:** GitHub Actions workflow covering `ruff`, offline contract self-test across all 7 adapters, production `check --deploy`, migration check, SQLite and PostgreSQL 16 (0 skipped) test suites, i18n `.po`/`.mo` + `makemessages` check, and Docker image smoke test.
- **Incremental ingestion & `gtc-web` upgrade path:** Per-run locking with conditional budget updates, incremental validation/summary state (`0002_run_stream_state` migration), `import_playtest_config` command preserving `collection_id`/`round_id`/`build_id`, and `docs/ingestion.md` + `docs/upgrading-from-gtc-web.md`.
- **Documentation, community files, and i18n:** English `docs/architecture.md`, `docs/operations.md`, `docs/adding-an-adapter.md`, `docs/versioning.md`; archived `gtc-web` Spanish phase diaries in `docs/history/`; `contracts/playtests/evidence/README.md`; `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, GitHub issue/PR templates; English source UI with compiled Spanish (`es`) locale and `scripts/i18n.py`.
- **Vendored HTMX:** Pinned `static/js/htmx.min.js` (2.0.4) with SHA-256 verification and zero third-party requests.
- **Adapter lifecycle enforcement:** `retired` adapters are rejected at ingestion with `422 unsupported_version`; `deprecated` and `retired` adapters are refused for new builds (imports excepted); builds no longer default to any adapter (migration `0004_adapter_lifecycle_and_review_bounds`).
- **Per-round `require_browser_origin`**, `PLAYTESTS_INGESTION_LIMITS` server policy (may only tighten contract limits, validated at startup), and a startup system check for `PLAYTESTS_ALLOWED_ORIGINS`.
- **Executable starter adapter** (`apps/playtests/adapters/starter.py`, `contracts/playtests/starter/`) walked through in `docs/adding-an-adapter.md`.
- **`docs/threat-model.md`:** public `collection_id`, optional `Origin`, data-poisoning and quota-flooding mitigations.
- **CI:** 90% coverage floor, Python 3.11 and 3.12 SQLite matrix, `docker compose config` check, Ruff `PIE`/`RET` rules.

### Changed
- Renamed `apps.alumni` to `apps.registry` and replaced hardcoded GTC branding with configurable `PLAYTESTS_OPERATOR_NAME`.
- Moved `/healthz/` and `/readyz/` to `apps/playtests/health.py` (breaking the `apps.core` -> `apps.playtests` import cycle) and fixed `/readyz/` to return bounded `503` on database outage and require a fresh purge heartbeat.
- Reordered receiver admission so malformed payloads, invalid adapters/UUIDs, and unknown `collection_id` values fail with `4xx` before touching the global rate circuit breaker.
- Replaced model `choices` on `PlaytestBuild.adapter` and `PlaytestBuild.ruleset` with registry validation in `clean()`.
- Switched round listings to SQL pagination, bounded cohort aggregation (`cohort_limit` in `limits.json`, 1000 runs), and chunked streaming JSON exports (`StreamingHttpResponse`).
- Updated adapters to raise transport-agnostic `ContractViolation` instead of HTTP status errors.
- One full-replay implementation shared by ingestion fallback, `import_playtest_config` and `rebuild_playtest_summaries`; summary and state histories are bounded with exact counters.
- `/readyz/` and `playtest_status --check` keep checking the purge heartbeat whenever stored runs or testers exist, even with collection disabled.
- `Referrer-Policy: no-referrer` everywhere; the reference nginx config never logs private paths, query strings or `Referer`; the privacy log filter also scrubs `Referer`.
- Blank `DJANGO_CSRF_TRUSTED_ORIGINS` falls back to `PUBLIC_BASE_URL`; Compose accepts an empty `DJANGO_SECURE_PROXY_SSL_HEADER` and builds the image once.
- Removed the unconfigured password-reset routes.

### Fixed
- Completed English-source model/admin localization with migration `0003_english_model_labels`, translated import-command messages, and locale-independent summaries using stable IDs with version bumps and bounded rebuilds.
- Rejected newline-suffixed UUIDs and non-string adapter values with `422` instead of `500`.
- Set `lock_timeout` and `statement_timeout` before acquiring row locks in `retention.reconcile()`.
- Enforced `PlaytestRun` project/round and tester/round invariants in `clean()` and `save()`.
- Lone surrogate code points anywhere in a batch are rejected with `4xx` instead of `500`.

## [0.9.0-beta] - 2026-12-09

### Added
- Initial public beta extraction of Playtest Lab as a standalone MIT-licensed repository from `gtc-web`.
- JSON Schema 2020-12 contracts and offline validator for *The Awakening of Cthulhu* (`awakening-1` through `awakening-6`) and *Lane Heroes* (`laneheroes-1`).
- Durable batch ingestion (`POST /api/playtests/v1/batches/`), private project-scoped review UI, design decision logs, bounded 6-month retention purge, and operational management commands.
- Historical synthetic validation evidence from phases E1–E6 (`contracts/playtests/evidence/`).

[Unreleased]: https://github.com/dzuritaa/playtest-lab/compare/v0.9.0-beta...HEAD
[0.9.0-beta]: https://github.com/dzuritaa/playtest-lab/releases/tag/v0.9.0-beta
