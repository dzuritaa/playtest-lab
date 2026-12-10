# Changelog

All notable changes to Playtest Lab are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (pre-1.0 beta).

## [Unreleased]

### Breaking
- Deployments must retain `apps.alumni` as a migrations-only installed app; runtime Studio and Project models now live in `apps.registry`.
- Awakening 5/6 reject runs exceeding six unique capstones or known talents. Awakening 6 limits `madness_dread` to 1,000,000,000. All existing valid contract fixtures remain accepted.
- Unpublished development databases that applied rewritten initial migrations must be recreated or restored from a published-release backup before upgrading.
- Game template filters moved from core `awakening_tags` / `lane_tags` to adapter-owned libraries. Custom templates must use `{% load adapter_tags %}`; filter names are now prefixed per adapter.
- Removed the unused `Studio.owner` and `Studio.members` fields (`registry.0003`); they never granted access.
- Default ingestion limits are now 1200 requests/min global and 120/min per project; the reference nginx limit is 2 r/s per IP with burst 16. Deployments that override `PLAYTESTS_INGESTION_LIMITS` keep their values.
- Private pages send a strict `Content-Security-Policy`; custom templates with inline scripts or styles must move them to static files.

### Added
- **Pluggable adapter core:** Typed `Adapter` and `FilterField` registry driven by `contracts/playtests/registry.json`, shared `v1/envelope.schema.json` (`urn:playtest-lab:envelope:1.0`) composed via `$ref`, built-in generic templates, and a synthetic third-adapter boundary test proving zero core/template/migration edits.
- **Privacy & comment controls:** Conservative contact redaction (emails, phone numbers, URLs, UUIDs) before storing free-text comments (`apps/playtests/comments.py`), per-round `comments_enabled` toggle, and uniform `@private` headers across HTML and JSON routes.
- **Platform hardening & deployment:** Fail-closed production settings (`DJANGO_DEBUG=false`, strong `DJANGO_SECRET_KEY` enforcement, HTTPS/HSTS/cookie defaults), wired `PlaytestPrivacyFilter` on Django and Gunicorn HTTP loggers, multi-stage non-root `Dockerfile` pinned to `uv.lock`, `.dockerignore`, Compose `migrate` and hourly `maintenance` purge services, and `deploy/` Nginx proxy + backup/restore runbook.
- **CI pipeline:** GitHub Actions workflow covering `ruff`, offline contract self-test across all 7 adapters, production `check --deploy`, migration check, SQLite and PostgreSQL 16 (0 skipped) test suites, i18n `.po`/`.mo` + `makemessages` check, and Docker image smoke test.
- **Incremental ingestion & `gtc-web` upgrade path:** Per-run locking with conditional budget updates, incremental validation/summary state (`0002_run_stream_state` migration), `import_playtest_config` command preserving `collection_id`/`round_id`/`build_id`, and `docs/ingestion.md` + `docs/upgrading-from-gtc-web.md`.
- **Documentation, community files, and i18n:** English `docs/architecture.md`, `docs/operations.md`, `docs/adding-an-adapter.md`, `docs/versioning.md`; archived `gtc-web` Spanish phase diaries in `docs/history/`; `contracts/playtests/evidence/README.md`; `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, GitHub issue/PR templates; English source UI with compiled Spanish (`es`) locale and `scripts/i18n.py`.
- **Vendored HTMX:** Pinned `static/js/htmx.min.js` (2.0.4) with SHA-256 verification and zero third-party requests.
- **Adapter lifecycle enforcement:** `retired` adapters are rejected at ingestion with `422 unsupported_version`; `deprecated` and `retired` adapters are refused for new builds (imports excepted); builds no longer default to any adapter (migration `0004_adapter_lifecycle_and_review_bounds`).
- **Per-round `require_browser_origin`**, `PLAYTESTS_INGESTION_LIMITS` server policy (may only tighten contract limits and must keep `requests_global_per_minute > requests_per_project_per_minute`), and eager WSGI startup validation (`config/wsgi.py`) plus Django system checks (`playtests.E001`, `playtests.E010`) for `PLAYTESTS_ALLOWED_ORIGINS` and `PLAYTESTS_INGESTION_LIMITS`.
- **Executable starter adapter** (`apps/playtests/adapters/starter.py`, `contracts/playtests/starter/`) walked through in `docs/adding-an-adapter.md`.
- **`docs/threat-model.md`:** public `collection_id`, optional `Origin`, data-poisoning and quota-flooding mitigations.
- **Observability:** `playtest_status --format prometheus` text exposition output, enriched retention timing/warning fields in `playtest_status` JSON, and alert recommendations in `docs/operations.md`.
- **Operator purge:** `purge_playtest_telemetry` deletes one round's, run's or tester's telemetry before expiry (dry-run by default, active staff operator required, closed rounds only for `--round`), releases retained quota and writes a `PlaytestOperatorPurge` audit row without player IDs (migration `0005`).
- **Summary rebuild failures:** permanently failing runs are marked (`rebuild_failed_at`, `rebuild_error`), skipped by scheduled passes and retried with `--retry-failed`; `playtest_status` and Prometheus report `summaries_failed_rebuild`.
- **External adapter registries:** `PLAYTESTS_ADAPTER_REGISTRIES` accepts JSON paths or modules exporting `REGISTRY_PATH`, merged with the built-in registry; duplicates and invalid entries fail as `playtests.E011`. The offline validator and `scripts/i18n.py` accept repeatable `--registry`.
- Adapters may implement `ruleset_of(event)` to pin a ruleset per event; the default is no event-level pinning.
- **CI:** 90% coverage floor, Python 3.11/3.12/3.13 SQLite matrix, `mypy` type checking, `pip-audit` dependency vulnerability audit against `uv.lock`, AST import-layering contract tests, `docker compose config` check, Dependabot config, and Ruff `PIE`/`RET` rules.

### Changed
- Restored immutable v0.9.0-beta migrations and added a tested, data-preserving forward upgrade into the registry schema; collection eligibility and identity checks run before project and global rate limits; Awakening summary versions are `awakening-5:5` and `awakening-6:4`, rebuild derived summaries after upgrading.
- Replaced hardcoded GTC branding with configurable `PLAYTESTS_OPERATOR_NAME`.
- Imports validate every event with the ingestion contract and roll back the entire import on any invalid record.
- Inline replay is bounded to 2,000 events; larger gap fills mark the run "summary pending rebuild". Compose maintenance and documented host cron rebuild pending summaries in bounded passes, with warning-only `summaries_pending_rebuild` status and Prometheus metrics.
- Extracted shared replay, import and scoping logic into `replay.py`, `importer.py` and `queries.py`.
- Contract self-test output now reports generic `streams` and `adapter_checks` keys instead of game-specific results.
- Moved `/healthz/` and `/readyz/` to `apps/playtests/health.py` (breaking the `apps.core` -> `apps.playtests` import cycle) and fixed `/readyz/` to return bounded `503` on database outage and require a fresh purge heartbeat.
- Reordered receiver admission so malformed payloads, invalid adapters/UUIDs, and unknown `collection_id` values fail with `4xx` before touching the global rate circuit breaker.
- Replaced model `choices` on `PlaytestBuild.adapter` and `PlaytestBuild.ruleset` with registry validation in `clean()`.
- Switched round listings to SQL pagination, bounded cohort aggregation (`cohort_limit` in `limits.json`, 1000 runs), and chunked streaming JSON exports (`StreamingHttpResponse`).
- Updated adapters to raise transport-agnostic `ContractViolation` instead of HTTP status errors.
- One full-replay implementation shared by ingestion fallback, `import_playtest_config` and `rebuild_playtest_summaries`; summary and state histories are bounded with exact counters.
- `/readyz/` and `playtest_status --check` keep checking the purge heartbeat whenever stored runs or testers exist, even with collection disabled, and stay ready while a bounded non-overdue purge backlog is actively progressing (failing on stale heartbeat, hard/stalled failure, or overdue runs past `MAINTENANCE_MAX_AGE_MINUTES`).
- `Referrer-Policy: no-referrer` everywhere; the reference nginx config never logs `/playtests/`, `/api/playtests/`, `/admin/playtests/`, query strings, or `Referer`; `PlaytestPrivacyFilter` covers `/admin/playtests/` and scrubs `Referer`.
- `.env.example` ships with `DJANGO_DEBUG=false` so Docker Compose quickstarts never boot Gunicorn in debug mode; Compose `maintenance` adds retry backoff, configurable `PURGE_*` throughput env vars, and clean `SIGTERM` handling.
- Replaced Spanish color tokens (`--marfil`, `--azul`, `--coral`) in `static/css/playtests.css` with semantic English tokens and button modifiers.
- Blank `DJANGO_CSRF_TRUSTED_ORIGINS` falls back to `PUBLIC_BASE_URL`; Compose accepts an empty `DJANGO_SECURE_PROXY_SSL_HEADER` and builds the image once.
- Removed the unconfigured password-reset routes.
- Exhausted daily or retained budgets are rejected before project and global rate windows, so a flooded project cannot consume shared capacity.
- Summary replay runs without locks and stores its result under the project lock only if the run did not change; database errors stay retryable.
- Scheduled purge isolates projects: a failing project is skipped for the rest of the pass and readiness still fails closed.
- The reference nginx config returns exact-origin CORS headers on its own 413/429/502/503/504 responses, so browser clients can read the status and retry.
- The Compose maintenance loop carries the rebuild cursor across passes and logs each failing command with its exit code.
- Docker base images are pinned by digest and tracked by Dependabot.
- Retired adapters keep their contract evidence: the self-test validates their fixtures explicitly while live ingestion rejects them.

### Fixed
- Comments stored by v0.9.0-beta are redacted with the current rules by migration `0006`; original receipt hashes are kept so queued client retries still match.
- Failure logs record only the exception type, never messages that could contain payload data.
- Completed English-source model/admin localization with migration `0003_english_model_labels`, translated import-command messages, and locale-independent summaries using stable IDs with version bumps and bounded rebuilds.
- Rejected newline-suffixed UUIDs and non-string adapter values with `422` instead of `500`.
- Set `lock_timeout` and `statement_timeout` before acquiring row locks in `retention.reconcile()`.
- Enforced `PlaytestRun` project/round and tester/round invariants in `clean()` and `save()`.
- Eliminated N+1 deferred-field query on `PlaytestRound.closed_at` in `check_open_round_origins`.
- Guarded `PlaytestRateWindow` deletion during `retention.purge()` with `expires_at__lte=cutoff` so renewed active rate windows cannot be deleted mid-purge.

## [0.9.0-beta] - 2026-12-09

### Added
- Initial public beta extraction of Playtest Lab as a standalone MIT-licensed repository from `gtc-web`.
- JSON Schema 2020-12 contracts and offline validator for *The Awakening of Cthulhu* (`awakening-1` through `awakening-6`) and *Lane Heroes* (`laneheroes-1`).
- Durable batch ingestion (`POST /api/playtests/v1/batches/`), private project-scoped review UI, design decision logs, bounded 6-month retention purge, and operational management commands.
- Historical synthetic validation evidence from phases E1–E6 (`contracts/playtests/evidence/`).

[Unreleased]: https://github.com/dzuritaa/playtest-lab/compare/v0.9.0-beta...HEAD
[0.9.0-beta]: https://github.com/dzuritaa/playtest-lab/releases/tag/v0.9.0-beta
