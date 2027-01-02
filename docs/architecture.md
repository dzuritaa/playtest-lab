# Architecture

Playtest Lab is a standalone Django 5.2 + PostgreSQL server that receives opt-in gameplay telemetry batches, validates them against closed JSON Schema 2020-12 contracts, renders project-scoped review pages, and physically purges expired runs on a 6-month retention schedule.

For locking, incremental validation/summary state, and concurrency guarantees inside the ingestion path, see [docs/ingestion.md](ingestion.md).

## First Unity connection

The [local workspace](../README.md#start-here) reuses the demo's loopback binding, credential bootstrap, PostgreSQL and maintenance services. Compose gives it separate volumes. The local startup creates an operator on an empty installation. The demo adds the read-only guard and seed data. Both mount their startup files from `demo/` outside the production image.

The panel calls `create_tutorial_round` in `apps/playtests/configuration.py` to create a standard build and paused synthetic round in one transaction. Opening the round freezes its label through the usual collection controls. The Unity sample loads the downloaded JSON for a single Editor session. In a game, `PlaytestActions` exposes the existing `PlaytestClient` operations to UnityEvents. Both use the same consent, queue, receipt and retention rules as custom C# integrations.

## External playtests

[Cloud](cloud.md) adds a verified owner-to-studio link for provisioning. Project membership still controls access. The owner starts with a maintainer membership on each game they create. Only a human confirmation in the dashboard can activate self-service human rounds. The server validates the label fingerprint under the round lock. The existing per-project budget update serializes admission for the last participant slot.

The Unity and Godot editor plugins use a short-lived, project-scoped bearer token. They import public configuration and can send synthetic runs through the existing receiver logic. WebGL and Godot desktop store the session in memory. All clients use the same standard contract. The [player invitation](invitations.md) is a separate signed capability. It exposes player instructions, one game destination and an optional survey. The survey stores counters separately from telemetry. Private ZIP files live outside the web root.

## Module map

| Path | Responsibility |
|---|---|
| `config/settings.py` | Fail-closed Django configuration, HTTPS/cookie hardening, `SECURE_REFERRER_POLICY = "no-referrer"`, strict `CONTENT_SECURITY_POLICY`, `CONN_MAX_AGE`/`CONN_HEALTH_CHECKS` and web DB `lock_timeout`/`statement_timeout`, validated `MAINTENANCE_MAX_AGE_MINUTES`, `PLAYTESTS_INGESTION_LIMITS` and `PLAYTESTS_ADAPTER_REGISTRIES` parsing, i18n (`en` source, `es` locale), `PlaytestPrivacyFilter` logging config. |
| `config/urls.py` | Root redirect (`/` -> `/playtests/`), `/healthz/`, `/readyz/`, `/admin/`, `/accounts/{login,logout,password_change}/`, `/api/playtests/v1/`, `/playtests/`. Unconfigured password-reset routes are omitted. |
| `config/wsgi.py` | WSGI entry point; calls `validate_startup_config()` eagerly so Gunicorn fails fast on invalid `PLAYTESTS_ALLOWED_ORIGINS` (`playtests.E001`), `PLAYTESTS_INGESTION_LIMITS` (`playtests.E010`), or `PLAYTESTS_ADAPTER_REGISTRIES` (`playtests.E011`). |
| `config/gunicorn.conf.py` | Gunicorn worker timeouts, `forwarded_allow_ips`, and privacy-filtered access/error logging. |
| `apps/core/` | Shared `TimeStampedModel` base, `MaintenanceHeartbeat` model, and `ContentSecurityPolicyMiddleware` (`middleware.py`). Never imports `apps.playtests`. |
| `apps/alumni/` | Migrations-only history app preserving the published `v0.9.0-beta` migration chain before moving tables and rows into `apps.registry` with all IDs intact. |
| `apps/registry/` | Minimal `Studio` and `Project` catalog linked 1:1 to `PlaytestProject`. Studio rows carry no access-control membership fields. |
| `apps/playtests/contract.py` | Pure-Python JSON Schema 2020-12 and strict-JSON validation shared by the HTTP receiver and the offline CLI validator (no Django/DB imports). |
| `apps/playtests/contract_limits.py` | Zero-Django loader for the published ceilings in `contracts/playtests/v1/limits.json`. |
| `apps/playtests/origins.py` | Canonical exact HTTPS origin validator (`valid_origin()`) shared by `models.py`, `receiver.py`, and `checks.py`. |
| `apps/playtests/adapters/` | Generic registry descriptors, resource loading/validation, executable starter, and resumable state encoding. Reference games live in optional `adapters_builtin` packages. The core registry contains `standard-1` only. |
| `apps/playtests/templatetags/adapter_tags.py` | Generic `{% load adapter_tags %}` entry point combining adapter-owned template libraries; rejects duplicate filter names. |
| `adapters_builtin/*_tags.py` | Reference-game template libraries registered through each adapter's `TEMPLATE_LIBRARY`; external games provide their own libraries. |
| `apps/playtests/errors.py` | Domain `ContractViolation(code, kind)` (no HTTP status codes) and transport `IngestionError(code, status, retry_after)`. |
| `apps/playtests/adapter_api.py` | Versioned public adapter API (`ADAPTER_API_VERSION`, `AdapterModule`, contract errors, limits, stream/sample helpers). |
| `adapters_builtin/` | Optional reference-game modules, registries and assets; loaded only when explicitly configured. |
| `playtest_lab/manifest.py`, `apps/playtests/configuration.py` | Closed versioned manifest and shared panel/API operations; stable build/round IDs, transactional idempotent apply and immutable definitions. |
| `apps/playtests/cloud/`, `editor.py` | Mailbox verification, studio provisioning, project limits and editor pairing. |
| `apps/playtests/invitations/`, `distribution.py` | Public invitation, aggregate feedback and gated archive downloads. |
| `apps/playtests/goals.py`, `comparison.py` | Editable checkpoint presets and same-project, same-type build comparisons. |
| `apps/playtests/remote.py` | Bearer-only project API for apply/dry-run, round controls, configuration, status and bounded reports; expiring hash-only credentials with read/configure scopes. |
| `apps/playtests/cohorts.py` | Shared panel/API cohort aggregation preserving summary availability and bounded coverage. |
| `apps/playtests/receiver.py` | Cookie-independent `POST /api/playtests/v1/batches/` endpoint, exact-origin CORS, bounded read, admission checks, and error mapping. |
| `apps/playtests/collection.py` | Single admission rule (`collection_error`) shared by configuration endpoints and ingestion. |
| `apps/playtests/rates.py` | SQL-backed fixed/burst rate windows with reserved per-project admission (`PlaytestRateWindow`) and expired-key cleanup. |
| `apps/playtests/ingestion.py` | Transactional batch persistence, idempotent receipts, conflict checks, budget accounting, and incremental summary updates. See [docs/ingestion.md](ingestion.md). |
| `apps/playtests/replay.py` | Shared full-replay library (`canonical`, `digest`, `replay`, `replay_run`, `save_state`, `stored_items`) used by ingestion fallback, summary rebuild, retention, and imports. |
| `apps/playtests/importer.py` | Reusable ID-preserving configuration and run import logic (validating imported events against the closed contract), invoked by `import_playtest_config`. |
| `apps/playtests/queries.py` | Shared project and round scoping queries used by both HTML review views and JSON configuration endpoints. |
| `apps/playtests/comments.py` | Regex redaction (`redact()`) stripping emails, phone numbers, URLs, and UUIDs from optional free-text comments before storage. |
| `apps/playtests/erasure_keys.py` | Round-scoped SHA-256 erasure digest helper (`tester_erasure_hash()`) shared by tester creation, admission, and maintenance. |
| `apps/playtests/forms.py` | Review filter form (`RoundFilterForm`), admin build form (`BuildForm`), and decision form (`DecisionForm`). |
| `apps/playtests/models.py` | Configuration models (`PlaytestProject`, `PlaytestMembership`, `PlaytestBuild`, `PlaytestRound`), telemetry models (`PlaytestTester`, `PlaytestRun`, `PlaytestRunState`, `PlaytestSession`, `PlaytestEvent`, `PlaytestComment`, `PlaytestReceipt`), budgets/rates, `PlaytestDecision`, `PlaytestTrafficHour`, `PlaytestOperatorPurge`, and `PlaytestErasure`. |
| `apps/playtests/permissions.py` | `is_active_user`, `is_operator` (`is_staff` + `playtests.manage_playtests`), `can_review`, and `can_configure`. |
| `apps/playtests/privacy.py` | Uniform `@private` decorator for HTML and JSON review/config views. |
| `apps/playtests/review.py` | Private HTML review UI, HTMX fragments, SQL-paginated listings, bounded cohort aggregation (`cohort_limit` in server policy, 1000 runs), streamed JSON exports, decision logging, and operator `/playtests/operations/`. |
| `apps/playtests/setup_forms.py`, `setup_views.py` | Native game, build, and round setup forms/views, client configuration downloads, and public data-label pages for `standard-1` telemetry. |
| `apps/playtests/views.py` | Private configuration JSON endpoints (`/playtests/projects/...`). |
| `apps/playtests/reporting.py` | Pure adapter-dispatch facade (`summarize_for`, `cohort_for`) with no game vocabulary. |
| `apps/playtests/summaries.py` | Stored summary reading (`observed_summary`) and bounded `rebuild()` for stale summaries. |
| `apps/playtests/retention.py` | Bounded physical purge (`purge()`), atomic audited operator purge (`operator_purge()`), hash-only erasure ledger (`export_erasures()`, `apply_erasures()`), and retained-budget reconciliation (`reconcile()`). |
| `apps/playtests/operations.py` | Aggregate hourly traffic recording (`observe()`), readiness checks (`retention_problems()`, `retention_warnings()`), operator `snapshot()`, and Prometheus exposition formatting (`format_prometheus()`). |
| `apps/playtests/checks.py` | Django system checks and WSGI startup validator (`validate_startup_config()`) validating `PLAYTESTS_ALLOWED_ORIGINS` exact HTTPS origins (`playtests.E001`), `PLAYTESTS_INGESTION_LIMITS` (`playtests.E010`), `PLAYTESTS_ADAPTER_REGISTRIES` (`playtests.E011`), and warning on active rounds missing from the allowlist (`playtests.W001`). |
| `apps/playtests/policy.py` | Runtime enforcement and E010 for tighten-only wire ceilings, adjustable server policy and operator project rate/budget overrides; global rate stays above each project rate and reservations stay within project rates. |
| `apps/playtests/health.py` | `/healthz/` (liveness) and `/readyz/` (database + retention heartbeat readiness). |
| `apps/playtests/log_filters.py` | `PlaytestPrivacyFilter` stripping private `/playtests/`, `/api/playtests/`, and `/admin/playtests/` paths, query strings, referrers, and exception details from HTTP logs. |
| `apps/playtests/management/commands/` | `import_playtest_config`, `playtest_access`, `playtest_adapters`, `playtest_cohort`, `playtest_erasures`, `playtest_maintenance`, `playtest_status`, `purge_playtests`, `purge_playtest_telemetry`, `rebuild_playtest_summaries`, and `reconcile_playtest_budget`. |
| `contracts/playtests/` | Shared v1 envelope schema, `limits.json`, `registry.json`, `label-1/`, per-adapter schemas/fixtures, offline `validate.py`, and `verify_export.py`. |
| `deploy/` | Reference Nginx reverse proxy (`deploy/nginx.conf`) and backup/restore runbook (`deploy/README.md`). |
| `templates/` & `static/` | Django templates (English source with `i18n` tags), CSS, and vendored HTMX 2.0.4 (`static/js/htmx.min.js`). |
| `locale/` & `scripts/i18n.py` | Spanish (`es`) `.po`/`.mo` catalog and pure-Python compilation/sync checker. |

## Request flows

### Ingestion (`POST /api/playtests/v1/batches/`)

```text
Game client (HTTPS, no cookies, exact Origin if browser)
  └─> Reverse proxy (deploy/nginx.conf: TLS, 2 req/s burst 16 per-IP limit, 64 KB cap,
      exact-origin CORS on Nginx-generated 413/429/502/503/504 errors)
        └─> receiver.batches()
              1. Method check (POST / OPTIONS only -> 405)
              2. Global switch PLAYTESTS_COLLECTION_ENABLED (off -> 503 Retry-After: 120)
              3. Exact HTTPS Origin check against PLAYTESTS_ALLOWED_ORIGINS (bad -> 403)
              4. OPTIONS preflight handling (204 with exact ACAO, Content-Type only)
              5. Content-Type == application/json and Content-Encoding == identity (else -> 415)
              6. Bounded read: max_body_bytes + 1 (64 KiB cap; 413 tells clients to split the batch)
              7. contract.validate_bytes(): strict UTF-8 JSON (no duplicate keys, no NaN/Inf or NUL strings/keys,
                 depth <= 12), envelope 1.0 + adapter JSON Schema 2020-12 + batch invariants
                 (errors -> 400 / 413 / 422 before touching rate tables)
              8. PlaytestRound lookup by collection_id (unknown -> 404 before rate buckets)
              9. ingestion.check_collection() + ingestion.check_identity() + erasure ledger + budget pre-check:
                 project enabled, round open/late window, exact round.browser_origin match, and
                 non-exhausted daily/retained project budget (paused -> 503, closed/revoked -> 410,
                 origin mismatch -> 403, ID mismatch -> 404, erased tester -> 410 tester_erased,
                 exhausted budget -> 429 before shared windows; rate/budget values use project policy)
             10. Per-project rate window (120/min)
             11. Global circuit-breaker rate window (1200/min, 10x project and 2 req/s IP ceilings) + expired window cleanup
             12. Per-run rate window (12/min, burst 6)
             13. ingestion.receive_batch(): transactional persist, dedup, comment redaction,
                 conflict detection (409), budget update, summary update -> 201 or 200 receipt
             14. operations.observe(): aggregate hourly counters (never fails the receipt)
```

Adapters raise `ContractViolation(code, kind)` where `kind` is `"invalid"`, `"conflict"`, or `"too_large"`. The receiver maps those kinds to HTTP `422`, `409`, and `413` so adapters stay independent of HTTP transport. When a browser or native client receives `413 payload_too_large` (from either Nginx's `client_max_body_size 64k` or the application), it recovers by splitting the queued batch into smaller event chunks (for example halving it) and retrying; if a single event still exceeds the limit, the client drops or quarantines that event so the queue does not stall.

Inside step 13, PostgreSQL locks follow `PlaytestProject FOR SHARE` → `PlaytestRound FOR SHARE` → `PlaytestRun FOR UPDATE` → a conditional `PlaytestBudget UPDATE` immediately before commit. Different runs can progress in parallel until the short budget update; batches for one run serialize. Purge, reconcile and run import take the project `FOR UPDATE` while mutating data. Rebuild replays without locks, then locks the project and verifies unchanged evidence before storing. Tester erasure matching uses an indexed persisted round-scoped digest and SQL cursor/limit/count, including restore application. SQLite serializes writers and does not provide these row-lock guarantees.

Current incremental state folds only new append events. Gap fills, out-of-order arrivals and missing/stale state replay runs with at most 2,000 stored events inline. Larger runs are marked pending, with run-wide validation and summaries deferred to bounded maintenance rebuild passes. For the complete lock hierarchy, fallback conditions and budget accounting, see [Ingestion internals](ingestion.md).

### Private review UI and exports (`/playtests/...`)

```text
Browser (authenticated session cookie)
  └─> @private (apps/playtests/privacy.py)
        1. Active user check (unauthenticated/inactive -> 302 to /accounts/login/?next=/playtests/,
           never leaking project/round/run UUIDs or ?tester= into the redirect)
        2. View authorization via PlaytestProject.objects.visible_to(user)
           and PlaytestRun.objects.visible_to(user) (excludes unassigned projects & expired runs)
        3. Adapter dispatch via adapters.descriptor(round_.build.adapter)
           - Filter form fields from adapter.filter_fields
           - Cohort summary bounded to `cohort_limit` (1000 most recent runs)
           - Run table paginated in SQL (50 per page); never scans PlaytestEvent rows on GET
           - Stale summaries reported explicitly instead of replaying events on GET
           - Exports use StreamingHttpResponse (chunked iterator across all matching runs/events)
        4. Uniform response headers on every response (including 302, 404, 405):
           Cache-Control: private, no-store
           X-Robots-Tag: noindex, nofollow
           Referrer-Policy: no-referrer
           Vary: Cookie, HX-Request, HX-Target
```

## Adapter registry and contract layout

Reference-game metadata lives in `adapters_builtin/registry.json`; operators register out-of-tree adapter catalogs via `PLAYTESTS_ADAPTER_REGISTRIES` (a JSON list or comma-separated list of registry JSON paths or Python module paths exposing `REGISTRY_PATH`). Startup loads the merged catalog into `apps.playtests.adapters.ADAPTERS` as immutable `Adapter` and `FilterField` dataclasses (rejecting duplicate adapter IDs or invalid entries via `playtests.E011`):

- **Wire safety:** An incoming `adapter` string is looked up in `ADAPTERS` after checking `isinstance(name, str)`. Wire values never construct module import paths or file paths.
- **No schema migrations for new games:** `PlaytestBuild.adapter` and `PlaytestBuild.ruleset` do not set database `choices`. Validation runs in `PlaytestBuild.clean()` against `ADAPTERS`, and admin dropdowns are populated dynamically in `BuildForm`.
- **Shared envelope:** `contracts/playtests/v1/envelope.schema.json` (`$id: urn:playtest-lab:envelope:1.0`) defines the transport fields (`schema_version`, UUIDv4 `$defs`, `clock`, `comment`, `events`, and common lifecycle events). Each adapter's `batch.schema.json` composes it via `allOf: [{"$ref": "urn:playtest-lab:envelope:1.0"}]` and `unevaluatedProperties: false`.
- **Wire ceilings and operator policy:** `contracts/playtests/v1/limits.json` holds wire/run ceilings, client queue hints, round windows and retention; `apps/playtests/policy_defaults.json` holds rate/budget/review defaults. Policy can rise or fall within safety bounds, and operator admin supports project rate/budget overrides. E010 checks effective bounds and global/project/reservation, event/body and paging relationships. See [policy](ingestion.md#operator-policy).
- **Presentation hooks:** Each `Adapter` specifies five template paths (`cohort_template`, `run_template`, `timeline_template`, `row_template`, `run_heading_template`), two summary table column labels, and `filter_fields`. Built-in generic templates under `templates/playtests/adapters/generic/` serve as defaults.

See [docs/adding-an-adapter.md](adding-an-adapter.md) and [docs/versioning.md](versioning.md) for details.

## Data model and retention lifecycle

```text
registry.Studio ──< registry.Project ──1:1 (PROTECT)── PlaytestProject
                                                         ├──< PlaytestMembership (user, reader|reviewer|maintainer, is_active)
                                                         ├──1:1 PlaytestBudget (daily_* and retained_* counters)
                                                         ├──< PlaytestOperatorPurge (read-only early-purge audit; no player IDs)
                                                         └──< PlaytestBuild (immutable adapter/ruleset/revision)
                                                                └──< PlaytestRound (collection_id, 30d window + 7d late)
                                                                       ├──< PlaytestDecision (survives purge; evidence_run SET_NULL)
                                                                       ├──< PlaytestErasure (hash-only tester erasure ledger; >= 6mo expiry)
                                                                       ├──< PlaytestTester (random UUID scoped to round; indexed client_id)
                                                                       └──< PlaytestRun (expires_at = first_received_at + 6 calendar months;
                                                                              summary, summary_version, rebuild_failed_at, rebuild_error,
                                                                              partial indexes on summary_version/expires_at by rebuild state)
                                                                              ├──1:1 PlaytestRunState (CASCADE; disposable folds)
                                                                              ├──< PlaytestSession (CASCADE)
                                                                              ├──< PlaytestEvent (CASCADE)
                                                                              ├──< PlaytestComment (CASCADE)
                                                                              └──< PlaytestReceipt (CASCADE)
```

Short-lived rate-limit state:

- `PlaytestRateWindow`: transient rate-window rows (2-minute expiry, cleaned on ingestion and purged when expired) keyed by `global`, `project:<project_id>`, and `run:<project_id>:<run_id>`. Never stores `tester_id`, IP addresses, or event payloads.

Separate aggregate operational tables with no player or project identifiers:

- `PlaytestTrafficHour`: UTC hourly aggregate counters purged after 14 days.
- `apps.core.MaintenanceHeartbeat`: records `last_run_at`, `last_success_at`, and `last_failures` for `purge_playtests`.

**Retention invariant:** A round can stay open at most 30 days (`max_round_open_days`), plus 7 days for queued offline uploads (`late_upload_days`)—37 days total. A run's `expires_at` is set once on first receipt to **6 calendar months** later (retries never extend it). Because 37 days is strictly less than 6 months, when a run expires its round's upload window has already closed (or was revoked), so `purge_playtests --apply` can physically delete the run and its cascaded children without retaining permanent run tombstones. `PlaytestRun.objects.visible_to()` hides expired runs immediately even before the next hourly purge runs.

`PlaytestRun.clean()` enforces that `run.project == run.round.build.project` and `run.tester.round == run.round`.

## Privacy boundaries

- **Opt-in consent:** Clients must obtain explicit opt-in consent before recording or sending events, allow playing without telemetry, and support stopping/clearing local queues.
- **No identity fields requested:** Closed schemas reject arbitrary keys (such as `email` or `username`). `tester_id` is a client-generated random UUIDv4 scoped to one round; it is not linked across rounds or devices.
- **Optional free-text comments:** `apps/playtests/comments.py` runs `redact()` before storage, replacing emails, phone numbers, URLs, and UUIDs with `[redacted]`, truncating to `max_comment_characters` (1000), and setting `PlaytestComment.redacted = True`. Operators can disable comments per round via `PlaytestRound.comments_enabled = False` (batches with comments still have their events accepted without triggering client retries, and no comment is stored). Comments expire and are deleted with their run.
- **Durable decisions:** `PlaytestDecision` validates free text with `validate_general_observation()` to reject UUIDs, email addresses, and raw telemetry JSON keys. When an attached `evidence_run` expires or is purged, the foreign key becomes `NULL` (`SET_NULL`) and the UI shows "Evidence expired or removed".
- **Private response headers, CSP, and client cache hygiene:** All private HTML and JSON routes carry `Cache-Control: private, no-store`, `X-Robots-Tag: noindex, nofollow`, `Referrer-Policy: no-referrer`, and `Vary: Cookie, HX-Request, HX-Target` (`config/settings.py` also defaults `SECURE_REFERRER_POLICY = "no-referrer"` globally). Every response carries a strict `Content-Security-Policy: default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'` from `apps.core.middleware.ContentSecurityPolicyMiddleware` (and defense-in-depth in `deploy/nginx.conf`). Review pages set `hx-history="false"`, load no third-party scripts (HTMX 2.0.4 is vendored in `static/js/htmx.min.js` with a checked SHA-256 hash), and omit analytics.
- **Private HTTP and proxy logging:** `PlaytestPrivacyFilter` is attached to `django.request`, `django.server`, `django.security`, `gunicorn.error`, and `gunicorn.access` in `config/settings.py` and `config/gunicorn.conf.py`. Any log record touching `/playtests/`, `/api/playtests/`, or `/admin/playtests/` (including via `Referer`) is rewritten to `playtest_http_response status=<code>` with exception tracebacks cleared. `deploy/nginx.conf` defines `log_format playtest_safe` (no query strings or `$http_referer`), suppresses access logs on private prefixes (including `/admin/playtests/`) via `map $uri $playtest_loggable`, sets `log_not_found off`, and limits `error_log` to `crit` (so Nginx cannot append raw client `Referer` headers to upstream/file error lines).

## Security model

For the full threat model—including why `collection_id` is a public write key in shipped builds, optional `Origin` behavior, and data-poisoning / quota-flooding mitigations—see [Threat Model & Data Integrity](threat-model.md).

- **Roles:**
  - **Operator:** active user with `is_staff=True` and `playtests.manage_playtests`. Manages Playtest Lab projects, memberships, builds, and rounds in `/admin/` and reads `/playtests/operations/`. Standard Django model permissions or studio membership alone never grant Lab administration. Creating `registry.Studio` and `registry.Project` catalog rows in `/admin/` uses standard Django `registry` model permissions (or superuser access).
  - **Maintainer:** active user with an active `PlaytestMembership(role="maintainer")` on a specific `PlaytestProject`. Has reviewer access to that project and can create its standard builds and rounds, open or resume synthetic rounds and pause any round in `/playtests/setup/`. An operator opens or resumes human rounds on managed projects. On Cloud projects, maintainers can do this after reviewing the public label and confirming player controls. Collection changes from the panel are logged as `playtest_collection_changed` with the user ID. The role grants no access to studio provisioning, memberships, `/admin/`, `/playtests/operations/` or purges. Use it to let a team or student run its own playtests on a shared server.
  - **Reviewer:** active user with an active `PlaytestMembership(role="reviewer")` on a specific `PlaytestProject`. Can view/export that project's rounds and runs and record `PlaytestDecision` notes (POST with CSRF).
  - **Reader:** active user with an active `PlaytestMembership(role="reader")`. Read-only access to review pages and exports for that project.
- **Public write-only collection address (`collection_id`):** `collection_id` routes ingestion to one round and never grants read access. Because it is embedded in shipped game builds, it is **not** a secret; see [Threat Model & Data Integrity](threat-model.md).
- **Exact CORS and `require_browser_origin`:** Browser origins must be valid `https://host[:port]` strings without paths or wildcards, validated at WSGI startup (`config/wsgi.py`) and `manage.py check` (`apps/playtests/checks.py`, `playtests.E001`) and matched against both `PLAYTESTS_ALLOWED_ORIGINS` and the round's `browser_origin`. Non-browser clients without an `Origin` header are accepted by default so native engines work; web-only rounds can opt into `PlaytestRound.require_browser_origin = True` to reject requests missing `Origin`.
- **Fail-closed production defaults:** `DJANGO_DEBUG` defaults to `False`. Startup raises `ImproperlyConfigured` if `DJANGO_SECRET_KEY` is missing, short, low-entropy, or contains development placeholders. When `DEBUG=False`, HTTPS redirect, HSTS, secure cookies, and proxy SSL header default to enabled. `PLAYTESTS_COLLECTION_ENABLED` defaults to `False`, every new round starts paused (`collection_paused=True`), and unconfigured password-reset routes are omitted from `config/urls.py`.
- **Edge protection:** The database rate windows protect quota accounting and act as a last-resort circuit breaker, not front-door DDoS protection. Production deployments must place a reverse proxy (such as `deploy/nginx.conf`) in front of Gunicorn for TLS termination, per-IP rate limiting, request timeouts, and a 64 KB body cap.

WSGI startup checks stored build adapter IDs against the configured registry (`E012`). New installations load only the core registry; external adapter packages plug in via `PLAYTESTS_ADAPTER_REGISTRIES` (see [adding an adapter](adding-an-adapter.md)).

Adapter registries optionally declare `django_app`; settings install that app and its locale directory automatically for built-in and external assets. E011 rejects summary-version collisions across different modules. Pending/stale/failed summaries contain no observations: aggregate denominators use current summaries only, tables/exports mark absence, and summary filters disclose exclusions. Wire ceilings are separate from server policy defaults and operator project rate/budget overrides; see [ingestion](ingestion.md).
