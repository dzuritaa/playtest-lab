# Changelog

All notable changes to Playtest Lab are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (pre-1.0 beta).

## [Unreleased]

- The Awakening 9 adapter (now maintained in the separate `playtest-lab-reference-adapters` repository) supports 0.16.0 with `alignment-14`. Review the investigation trail and counter-ritual and filter migrated runs separately.

- The optional `awakening-8` adapter (now in `playtest-lab-reference-adapters`) accepts `alignment-11`, `alignment-12` and `alignment-13` for Awakening 0.13.0 through 0.15.0. Update the reference package before importing those builds.
- Apply migration `0013_cloud_workspace` before using this checkout. New self-service studio signup and ZIP hosting are opt-in. See [Cloud setup](docs/cloud.md).
- Prepare a build from a design question, invite players by revocable link and review separate survey totals. Compare two builds in the same project without mixing human and synthetic rounds.
- Pair the Unity Editor with a temporary token, import settings into the scene, test synthetic uploads and add consent and checkpoint components. Unity WebGL and Godot 4 desktop support session-only collection.
- Install the [Godot 4 desktop SDK](packages/godot/README.md) (`0.2.0`) by building `dist/playtest-godot.zip` from the checkout (`scripts/build_godot_sdk.py`) or copying `addons/playtest_lab`. Pair the editor with a 15-minute in-memory token (**Revoke editor token** in the panel) or import a final JSON, send a synthetic test and optionally add the `PlaytestLab` autoload. Use the **Scene components** tab to add EN/ES consent controls (`PlaytestConsent`) and signal-wired checkpoints and run endings, try the **Signal relay** no-code example (`components.tscn`), or record declared custom events from GDScript.
- Start an editable local workspace with Docker Compose and prepare the Unity tutorial from a game title. The test starts paused and uses the existing standard telemetry contract.
- The Unity sample accepts a configuration file in Play mode. Playtest Actions connects existing UnityEvents to consent, checkpoints, completion and local record controls.
- Local and demo stacks build their shared image once to avoid concurrent image export conflicts.

## [0.10.0-beta.3] - 2026-12-23

Server `0.10.0b3` and Unity SDK `0.1.3`. Upgrading from beta 2 requires no database migration or summary rebuild. See the [upgrade and rollback notes](docs/versioning.md#upgrading-from-v0100-beta2-to-v0100-beta3).

### Added

- Distribution artifacts include a SHA-256 manifest for the native CLI and optional adapter archives.
- Standard rounds offer a separate aggregate-only JSON download. It omits per-run records and identifiers, retains coverage and sample limits, and requires an unfiltered round. The existing download is labeled **Download per-run details**.
- `awakening-8` reference adapter for *The Awakening of Cthulhu* 0.12.0 (`alignment-10`): records each narrative page when it opens (`page_opened`), with the choices offered and the ones the player could pay, and accepts the eight new choices.

### Fixed

- Unity 6 desktop players can export retained observations and view their deletion ID before opting in again, including after a restart. Local access respects seven-day expiration and round boundaries. The tutorial reports storage failures and lets players retry cleanup.
- Standard round reports now distinguish received endings from complete recordings. The panel, API, CLI and round export use the same `observed_runs` denominator for `complete_runs`, `partial_runs` and `runs_with_gaps`. Existing per-run summaries need no rebuild.
- Unity SDK (`packages/unity`): HTTP `410` now clears local history and `tester_id` only when the response body reports `tester_erased`; `collection_closed` and `run_expired` stop uploads while preserving local records so players can still export or request deletion (calling `SetConsent(false)` clears them explicitly). `BeginRun()` now sets `LastError` when rejected (including an elapsed local `closes_at`), and `Track()` / `Configure()` surface safe validation messages naming the failing event or property without echoing values or credentials.
- Remote configuration API (`apps/playtests/remote.py`): avoid `select_for_update()` row locks on read-only `GET` endpoints (`status`, `config`, `report`), and return `"collection_error": "retention_paused"` from `status` when uploads are blocked by overdue or failed retention maintenance (while keeping `503 collection_paused` on the wire ingestion endpoint).
- Standard build setup form (`apps/playtests/setup_forms.py`): reject fractional bounds on `integer` custom event properties (such as `0.5`..`0.9`) and store `min`/`max` as integers instead of floats.
- Round admin (`apps/playtests/admin.py`): mark `is_test` read-only on existing rounds and `comments_enabled` read-only after opening, matching `PlaytestRound.clean()`, and expose `is_test` in the list display and filters.
- First-playtest guide (`apps/playtests/review.py`): advance step 4 to the active step once a round is opened before the first run arrives, and point step 5 to an existing paused human round's connection page instead of prompting to create a duplicate human round.
- Round connection checklist (`apps/playtests/setup_views.py`, `templates/playtests/setup/`): refresh the `DRAFT`/`FINAL` download notice and data-label card via HTMX out-of-band swaps (`hx-select-oob`) during the 5-second poll, show `"Ready to receive uploads. Waiting for the first run."` when only the first upload is pending, and reuse the stored `round.label_sha256` once frozen.
- Project overview (`templates/playtests/project.html`, `apps/playtests/review.py`): display `Synthetic`/`Human`, `Paused` (when open and paused), and unexpired run counts on round cards, and include a direct **Create a round for this build** button when filtering an empty `standard-1` build.
- Data label page (`templates/playtests/label.html`): hide the comment length/count and redaction lines when `comments.stored` is false (canonical JSON and SHA-256 unchanged).
- Standard round outcomes (`playtest_tags.py`, `templates/playtests/adapters/standard/row.html`): translate `completed` and `failed` via `outcome_label` instead of printing raw outcome IDs.

## [0.10.0-beta.2] - 2026-12-18

### Added

- Edit recorded `PlaytestDecision` notes in the review panel (`review/.../decisions/<id>/edit/`) so reviewers, maintainers, and operators can revise findings and attach `follow_up_build` or `follow_up_round` after the next build is created. Preserves `created_by` and `evidence_attached`, and hides/clears expired `evidence_run` IDs so expired unpurged runs cannot block updates.
- Account navigation in the private review header with **Change password** and **Sign out** (POST with CSRF), `LOGOUT_REDIRECT_URL = "/accounts/login/"`, and CSP-clean `registration/password_change_form.html` and `registration/password_change_done.html` templates matching the login screen.
- Guided first-playtest checklist on the project page: shows ordered setup steps from build configuration through the first run and operator-opened human rounds, marks completed steps from project data, exposes one primary action at a time for maintainers/operators (read-only for readers and reviewers), hides the build filter until a build exists, and collapses into a summary once a round exists. The empty games index also notes that a maintainer account is needed to configure a game.
- Project `maintainer` role (migration `playtests.0012`). Maintainers review their project and create standard builds and rounds, open synthetic rounds and pause collection for that project only, so a team or student can run its own playtests on a shared server without operator rights. Opening or resuming human rounds, games, memberships, admin, diagnostics and purges remain operator-only. Panel collection changes are logged with the user ID. Before reversing `0012`, change or deactivate maintainer memberships.
- Operator cohort provisioning command (`manage.py playtest_cohort`) reading a JSON or CSV team roster, atomically creating studios, games, non-staff accounts, and `PlaytestMembership` rows (`maintainer`/`reviewer`/`reader`), supporting `--dry-run`, refusing existing game titles or usernames unless `--reuse-existing` is passed, and writing generated one-time passwords once to a new mode-`0600` file (never to stdout or logs).
- Shared-instance deployment and cohort onboarding guide in `docs/operations.md` (PaaS web + maintenance layout, managed PostgreSQL, `/healthz/` vs `/readyz/`, lowered per-project limits, edge TLS/rate-limit proxy, and operator-handled player deletion requests).

### Changed

- Project-scoped API/CLI `configure` tokens (`POST /api/playtests/v1/projects/<id>/rounds/<id>/<action>/collection/`) now enforce the same boundary as the web `maintainer` role: opening or resuming human rounds (`is_test: false`) returns `403 operator_required` (operators open/resume human rounds in the panel or `/admin/`), and non-`standard-1` rounds return `404 round_unavailable`. Project tokens can still pause any `standard-1` round of their project.
- `playtest doctor` now falls back to verifying reachability and matching round IDs via the round's public `/playtests/labels/<round_id>/label.json` when a hardened reverse proxy (such as `deploy/nginx.conf`) restricts `/readyz/` (`403`/`404`), reporting `"scope": "configuration_and_public_label"` and `"readiness": "restricted"` without claiming readiness was verified. Degraded `/readyz/` (`503`) and redirects still fail without fallback.
- Bumped the server package to `0.10.0b2` (`v0.10.0-beta.2`) and the Unity 6 desktop package (`gg.gametimecontinuum.playtest-lab`) to `0.1.2` (packaging `label_status` and `ConfigurationWarning`), and updated `docs/upgrading-from-gtc-web.md` and `docs/versioning.md` to reflect *The Awakening of Cthulhu* `0.11.0`, `gtc-web` migrations `0001`–`0015`, `awakening-7`, and `alignment-9`.
- The round connection page shows one checklist (server, project, round, web origin, first upload) with the next step for each missing item. It refreshes every 5 seconds until the first upload arrives, and announces a server-wide pause once instead of on each refresh.
- The README starts with three paths: try the demo, connect a Unity game to an existing server, or host the server. Development commands moved to CONTRIBUTING.md and release upgrade notes to docs/versioning.md.
- `config/gunicorn.conf.py` now defaults its bind address to `0.0.0.0:$PORT` when `PORT` is set, keeping `GUNICORN_BIND` as the explicit override and `0.0.0.0:8000` as the fallback.
- New standard rounds default to synthetic tests with free-text comment storage off in the panel and CLI. Human playtests and comment storage are separate choices. Existing rounds, imports and reference adapters keep their settings.
- The first game can use its title as the studio name. Custom event properties and web origins are now in expandable sections that work without JavaScript.
- The CLI explains known remote failures and suggests a next step without printing server messages. JSON diagnostics and exit codes retain their format and meaning.
- CI runs standard telemetry and public label tests without reference adapters as well as in the full test matrix.

### Data safety

- Batch ingestion now refuses new uploads with `503 collection_paused` and `Retry-After: 120` whenever shared retention readiness (`operations.retention_problems`, cached for 5 seconds and cleared on purge) reports a stale, failed, or overdue purge. Fresh installations with collection disabled and no stored data remain unblocked; uploads resume automatically once a purge pass succeeds. The connection page shows an accessible operator alert while retention maintenance blocks uploads.
- Client configurations now include an optional `label_status` (`"draft"` before first opening, `"final"` once the data label is frozen) and download as `playtest-<status>-<round>.json`. The connection page and CLI (`config export`, `init --from`, `doctor`) surface DRAFT/FINAL notices, and the Unity client logs and exposes `ConfigurationWarning` (shown in the Tutorial sample) when a non-synthetic round uses a draft configuration. Older configurations without `label_status` remain valid, older SDKs ignore the new field, and wire batches are unchanged.

## [0.10.0-beta.1] - 2026-12-15

### Player controls and distribution

- Human standard rounds require a public operator contact at first opening. Compose forwards the setting. Existing frozen labels keep their original data.
- The English and Spanish label highlights how to stop sharing, check the local record and request deletion. Unity 0.1.1 lets players retrieve their ID without resuming collection.
- The verifier marks unbound, empty and partial checks as LIMITED PASS in human output. JSON verdicts and exit codes retain their meaning. Empty or gapped histories no longer set `complete_record` to true.
- The optional Awakening archive includes the version 7 schema. Spanish summaries include both new outcomes.

### Standard telemetry

- Scheduled standard rounds publish canonical JSON/EN–ES data labels; client configurations and Unity exports retain their SHA-256. Offline `label` and `verify-export` commands reuse ingestion validators, disclose omitted/unbound records and list limits. Comments freeze once a round opens. The synthetic demo includes bound PASS/FAIL exports and a public label page.

- Add versioned developer manifests, local schema/validation, authenticated CLI apply/dry-run, round controls, public configuration exports, status and aggregate reports.
- Add hash-only, expiring and revocable project credentials (migration `0010`) and shared panel/API configuration operations.
- Ship standard telemetry independently; package reference games as optional archives and block missing historical adapters with a read-only preflight and startup check.
- Add independent synthetic CLI/HTTP integration, package isolation and PostgreSQL apply-concurrency checks. External studio/LLM acceptance remains pending.

### Breaking
- Adapter registry entries must declare `api_version: 1`; game modules and templates moved to the installed `adapters_builtin` package, with unchanged wire IDs and schemas. Custom templates using game filters must use the `adapters_builtin__` namespace.
- Deployments must retain `apps.alumni` as a migrations-only installed app; runtime Studio and Project models now live in `apps.registry`.
- Awakening 5/6 reject runs exceeding six unique capstones or known talents. Awakening 6 limits `madness_dread` to 1,000,000,000. All existing valid contract fixtures remain accepted.
- Unpublished development databases that applied rewritten initial migrations must be recreated or restored from a published-release backup before upgrading.
- Game template filters moved from core `awakening_tags` / `lane_tags` to adapter-owned libraries. Custom templates must use `{% load adapter_tags %}`; filter names are now prefixed per adapter.
- Removed the unused `Studio.owner` and `Studio.members` fields (`registry.0003`); they never granted access.
- Default ingestion limits are now 1200 requests/min global and 120/min per project; the reference nginx limit is 2 r/s per IP with burst 16. Deployments that override `PLAYTESTS_INGESTION_LIMITS` keep their values.
- Private pages send a strict `Content-Security-Policy`; custom templates with inline scripts or styles must move them to static files.

### Added
- Standard telemetry adapter with immutable per-build definitions, closed custom-event properties, incremental summaries and gap-aware checkpoint timing.
- Operator setup forms for games, builds and paused rounds; project-scoped public configuration downloads, connection status and immutable synthetic-round labels.
- Initial Unity 6 desktop package with consent controls, bounded durable queues, stable retries across restart, local export and a tutorial sample.
- Portable developer CLI (`init`, `validate`, `doctor`) and native executable packaging; versioned server-image distribution workflow and configurable Compose image names.
- Migration `0009` adds build definitions and synthetic-round labels without changing existing adapter contracts.
- Shared `playtest_maintenance --once`/`--loop` command for Compose and cron: bounded purge/rebuild passes, cursor continuation, failure backoff, retention readiness and graceful signal shutdown.
- Machine-readable receipt schema and error/action catalog, checked by the offline self-test and HTTP receiver regression tests without changing the self-test output.
- Optional per-project rate, reserved-share, burst and budget overrides in operator admin; server policy defaults now live outside the wire contract and may rise or fall within validated safety bounds (`0008`).
- Registry-level `django_app` installs external/built-in template apps and locale directories without settings edits; E011 rejects invalid assets and summary-version collisions across different modules.
- Versioned public `adapter_api` facade and `AdapterModule` Protocol; E011 and WSGI eagerly validate modules, schemas, fixture manifests, template libraries and template paths.
- Guaranteed per-project admission reservation (6 requests/min by default) above the shared global breaker, with PostgreSQL saturation coverage and a documented total load bound; run burst capacity is configurable in policy.
- **Pluggable adapter core:** Typed `Adapter` and `FilterField` registry driven by built-in/external package catalogs, shared `v1/envelope.schema.json` (`urn:playtest-lab:envelope:1.0`) composed via `$ref`, built-in generic templates, and a synthetic third-adapter boundary test proving zero core/template/migration edits.
- **Privacy & comment controls:** Conservative contact redaction (emails, phone numbers, URLs, UUIDs) before storing free-text comments (`apps/playtests/comments.py`), per-round `comments_enabled` toggle, and uniform `@private` headers across HTML and JSON routes.
- **Platform hardening & deployment:** Fail-closed production settings (`DJANGO_DEBUG=false`, strong `DJANGO_SECRET_KEY` enforcement, HTTPS/HSTS/cookie defaults), wired `PlaytestPrivacyFilter` on Django and Gunicorn HTTP loggers, multi-stage non-root `Dockerfile` pinned to `uv.lock`, `.dockerignore`, Compose `migrate` and hourly `maintenance` purge services, and `deploy/` Nginx proxy + backup/restore runbook.
- **Erasure ledger (`PlaytestErasure`, migration `0007`):** Tester-scoped `purge_playtest_telemetry --tester` writes a hash-only ledger entry (`sha256(round_id || ":" || tester_uuid)`, no pepper, expiry `>=` telemetry retention) in the same transaction as deletion. Scheduled `purge_playtests` re-applies active ledger entries and expires old ones; `playtest_erasures export|apply` exports and re-applies hashes across backup restores (`deploy/README.md`).
- **Compose-stack CI job:** Brings up the full PostgreSQL + `migrate` + `web` + `maintenance` Compose stack in GitHub Actions and verifies `migrate` exits 0, `web` `/readyz/` returns 200, and `maintenance` reports healthy.
- **CI pipeline:** GitHub Actions workflow covering `ruff`, `mypy`, `pip-audit`, offline contract self-test across all 7 adapters, production `check --deploy`, migration check, SQLite and PostgreSQL 16 (0 skipped) test suites, i18n `.po`/`.mo` + `makemessages` check, Docker image smoke test, and full Compose-stack verification.
- **Incremental ingestion & `gtc-web` upgrade path:** Per-run locking with conditional budget updates, incremental validation/summary state (`0002_run_stream_state` migration), `import_playtest_config` command preserving `collection_id`/`round_id`/`build_id`, and `docs/ingestion.md` + `docs/upgrading-from-gtc-web.md`.
- **Documentation, community files, and i18n:** English `docs/architecture.md`, `docs/operations.md`, `docs/adding-an-adapter.md`, `docs/versioning.md`; archived `gtc-web` Spanish phase diaries in `docs/history/`; `contracts/playtests/evidence/README.md`; `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, GitHub issue/PR templates; English source UI with compiled Spanish (`es`) locale and `scripts/i18n.py`.
- **Vendored HTMX:** Pinned `static/js/htmx.min.js` (2.0.4) with SHA-256 verification and zero third-party requests.
- **Adapter lifecycle enforcement:** `retired` adapters are rejected at ingestion with `422 unsupported_version`; `deprecated` and `retired` adapters are refused for new builds (imports excepted); builds no longer default to any adapter (migration `0004_adapter_lifecycle_and_review_bounds`).
- **Per-round `require_browser_origin`**, `PLAYTESTS_INGESTION_LIMITS` server policy (wire ceilings only tighten; operational policy may rise or fall within validated bounds and must keep `requests_global_per_minute > requests_per_project_per_minute`), and eager WSGI startup validation (`config/wsgi.py`) plus Django system checks (`playtests.E001`, `playtests.E010`) for `PLAYTESTS_ALLOWED_ORIGINS` and `PLAYTESTS_INGESTION_LIMITS`.
- **Executable starter adapter** (`apps/playtests/adapters/starter.py`, `contracts/playtests/starter/`) walked through in `docs/adding-an-adapter.md`.
- **`docs/threat-model.md`:** public `collection_id`, optional `Origin`, data-poisoning and quota-flooding mitigations.
- **Observability:** `playtest_status --format prometheus` text exposition output, enriched retention timing/warning fields in `playtest_status` JSON, and alert recommendations in `docs/operations.md`.
- **Operator purge:** `purge_playtest_telemetry` deletes one round's, run's or tester's telemetry before expiry (dry-run by default, active staff operator required, closed rounds only for `--round`), releases retained quota and writes a `PlaytestOperatorPurge` audit row without player IDs (migration `0005`).
- **Summary rebuild failures:** permanently failing runs are marked (`rebuild_failed_at`, `rebuild_error`), skipped by scheduled passes and retried with `--retry-failed`; `playtest_status` and Prometheus report `summaries_failed_rebuild`.
- **External adapter registries:** `PLAYTESTS_ADAPTER_REGISTRIES` accepts JSON paths or modules exporting `REGISTRY_PATH`, merged with the built-in registry; duplicates and invalid entries fail as `playtests.E011`. The offline validator and `scripts/i18n.py` accept repeatable `--registry`.
- Adapters may implement `ruleset_of(event)` to pin a ruleset per event; the default is no event-level pinning.
- **CI:** 90% coverage floor, Python 3.11/3.12/3.13 SQLite matrix, `mypy` type checking, `pip-audit` dependency vulnerability audit against `uv.lock`, AST import-layering contract tests, `docker compose config` check, and Ruff `PIE`/`RET` rules.

### Changed

- CLIs built before the data-label change reject new configurations; update the CLI.
- Dependency, GitHub Actions, and Docker base-image updates are managed manually on demand (removed `.github/dependabot.yml`; CI continues to enforce `pip-audit` against `uv.lock`).
- HSTS subdomain coverage and preload now default to false and require explicit operator opt-in; CI enables both for deployment checks. Compose supports `PLAYTEST_LAB_IMAGE_TAG` (default `local`).
- Nginx protects private/probe paths with or without trailing slashes and applies ingestion limits/log suppression to the whole `/api/playtests` prefix.
- Project round listings are paginated while preserving the build filter. Ingestion and retention share calendar-month expiry arithmetic with existing import names preserved.
- Development/support status now matches `0.10.0.dev0`; operations document shared admission/traffic rows, per-process cohort caching and external adapter locale ownership.
- Bumped package version in `pyproject.toml` to `0.10.0.dev0` to distinguish unreleased changes from `0.9.0-beta`.
- `purge_playtests --apply` now uses distinct exit codes (`0` complete, `3` progressing backlog, `1` hard failure/stalled); Compose `maintenance` and documented host cron/restore loops continue cleanly on `3` and alert only on failures.
- PostgreSQL connections default to `CONN_MAX_AGE=60` with `CONN_HEALTH_CHECKS=True` plus web-side `lock_timeout=2000ms` and `statement_timeout=10000ms` (`DJANGO_CONN_MAX_AGE`, `DJANGO_DB_LOCK_TIMEOUT_MS`, `DJANGO_DB_STATEMENT_TIMEOUT_MS`), mapping lock timeouts (`LockNotAvailable`) to HTTP `503 Retry-After`.
- Summary rebuild selection and status counts use indexed columns (`playtest_run_summary_active`, `playtest_run_summary_failed`, plus `playtest_tester_client_id` for tester purges in migration `0007`) without 3-table joins or JSON comparisons.
- Restored immutable v0.9.0-beta migrations and added a tested, data-preserving forward upgrade into the registry schema; collection eligibility and identity checks run before project and global rate limits; Awakening summary versions are `awakening-5:5` and `awakening-6:4`, rebuild derived summaries after upgrading.
- Replaced hardcoded GTC branding with configurable `PLAYTESTS_OPERATOR_NAME`.
- Imports validate every event with the ingestion contract and roll back the entire import on any invalid record.
- Inline replay is bounded to 2,000 events; larger gap fills mark the run "summary pending rebuild". Compose maintenance and documented host cron rebuild pending summaries in bounded passes, with warning-only `summaries_pending_rebuild` status and Prometheus metrics.
- Extracted shared replay, import and scoping logic into `replay.py`, `importer.py` and `queries.py`.
- Contract self-test output now reports generic `streams` and `adapter_checks` keys instead of game-specific results.
- Moved `/healthz/` and `/readyz/` to `apps/playtests/health.py` (breaking the `apps.core` -> `apps.playtests` import cycle) and fixed `/readyz/` to return bounded `503` on database outage and require a fresh purge heartbeat.
- Reordered receiver admission so malformed payloads, invalid adapters/UUIDs, and unknown `collection_id` values fail with `4xx` before touching the global rate circuit breaker.
- Replaced model `choices` on `PlaytestBuild.adapter` and `PlaytestBuild.ruleset` with registry validation in `clean()`.
- Switched round listings to SQL pagination, bounded cohort aggregation (`cohort_limit` in server policy, 1000 runs), and chunked streaming JSON exports (`StreamingHttpResponse`).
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
- Docker base images are pinned by digest.
- Retired adapters keep their contract evidence: the self-test validates their fixtures explicitly while live ingestion rejects them.

### Fixed
- Erased testers receive terminal `410 tester_erased` before rate admission and under ingestion locks; tester purge removes newly committed in-flight runs. `player_request` requires `--tester`; other run/round purges are documented as not restore-durable.
- Migration `0008_tester_erasure_hash_and_project_policy` preserves data, backfills/indexes round-scoped tester digests, and makes scheduled/restore erasure discovery use SQL cursor/limit/count instead of Python tester/backlog scans.
- Pending, stale and failed summaries are unavailable in tables/exports, excluded from gameplay aggregates and their denominators, and disclosed as exclusions when summary filters apply.
- Shared contract validation rejects U+0000 in nested string values and object keys before HTTP admission and on historical import; offline negative fixtures cover it.
- `playtest_status --check` and `/readyz/` use identical retention readiness, including max age zero and an empty instance with collection disabled.
- Operator purge deletion, retained budget release, tester erasure ledger write, and `PlaytestOperatorPurge` counter updates now commit or roll back atomically per group.
- Valid summary writes in `replay.store_replay()` clear `rebuild_failed_at` and `rebuild_error`.
- Migration `0006_redact_legacy_comments` is now self-contained with zero live application imports or runtime policy reads.
- Removed the web HTTP `HEALTHCHECK` from `Dockerfile` and gave each Compose service an accurate health check (`migrate` disabled, `web` `/readyz/`, `maintenance` `playtest_status --check`), forwarded `GUNICORN_GRACEFUL_TIMEOUT` and `GUNICORN_KEEPALIVE` in `docker-compose.yml`, added `.mypy_cache` to `.dockerignore`, validated `MAINTENANCE_MAX_AGE_MINUTES` (`>= 0`, `ImproperlyConfigured`), and bounded the quarantine restore loop in `deploy/README.md`.
- Updated README and CONTRIBUTING contract self-test baseline (`220` rejected cases) and synced `docs/architecture.md`, `docs/operations.md`, and `docs/upgrading-from-gtc-web.md`.
- Matching receipts remain available at all four exhausted project budget ceilings; changed-content retries remain conflicts and new over-budget batches remain rejected.
- Historical imports accept unexpired runs for retired adapters; comment deduplication trusts stored original-content hashes across redaction changes; valid ingestion summaries clear previous rebuild failures.
- Shared abandonment reasons are bounded to 64 characters; every existing contract fixture remains valid or rejected as before.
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

[Unreleased]: https://github.com/dzuritaa/playtest-lab/compare/v0.10.0-beta.3...HEAD
[0.10.0-beta.3]: https://github.com/dzuritaa/playtest-lab/releases/tag/v0.10.0-beta.3
[0.10.0-beta.2]: https://github.com/dzuritaa/playtest-lab/releases/tag/v0.10.0-beta.2
[0.10.0-beta.1]: https://github.com/dzuritaa/playtest-lab/releases/tag/v0.10.0-beta.1
[0.9.0-beta]: https://github.com/dzuritaa/playtest-lab/releases/tag/v0.9.0-beta
