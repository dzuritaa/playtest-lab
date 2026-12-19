# Threat Model & Data Integrity

Playtest Lab is designed to be self-hosted or operated on behalf of independent studios, schools, and game jams without collecting player accounts, emails, or device fingerprints. That opt-in posture, with no identity fields and best-effort redaction of free text, shapes what the server can and cannot guarantee—especially at the public ingestion endpoint.

## Assets

| Asset | Sensitivity | Retention / storage |
|---|---|---|
| Detailed playtest telemetry (`PlaytestRun`, `PlaytestSession`, `PlaytestEvent`, `PlaytestReceipt`, `PlaytestRunState`) | Private to assigned project members | 6 calendar months from first receipt; physically purged by `purge_playtests --apply` |
| Optional free-text player comments (`PlaytestComment`) | Private; may contain accidental PII despite redaction | Redacted before storage; purged with the parent run; can be disabled per round (`comments_enabled=False`) |
| Scoped identifiers (`tester_id`, `run_id`, `project_id`, `round_id`) | Private operational metadata (not cross-round identity, but must not escape into long-lived logs) | Never logged by Django/Gunicorn (`PlaytestPrivacyFilter`, covering `/playtests/`, `/api/playtests/`, and `/admin/playtests/`) or reference Nginx (`playtest_safe` + `no-referrer` + suppressed access logs on `/playtests/`, `/api/playtests/`, and `/admin/playtests/`) |
| Design decisions (`PlaytestDecision`) | Private to assigned project members | Retained beyond 6-month purge; validated against UUIDs, emails, and raw telemetry JSON |
| Reviewer/operator accounts and session cookies | Sensitive credentials | Django auth (`HttpOnly`, `Secure`, `SameSite=Lax` cookies in production); password-reset routes disabled without SMTP |
| Server secrets (`DJANGO_SECRET_KEY`, `DATABASE_URL` / `POSTGRES_PASSWORD`) | Critical | Environment-only in production (`.env` ignored when `DJANGO_ENV=production`) |
| Daily and retained project quotas, database availability | Service availability & data integrity | Protected by edge proxy limits, rate windows, and per-project daily/retained ceilings |

## Actors

- **Opted-in player (game client):** Runs a shipped web, desktop, or mobile build. Sends schema-valid telemetry batches over HTTPS without cookies or login credentials.
- **Untrusted third party (script / browser attacker):** Anyone on the internet who can download or inspect a shipped game build, read its embedded configuration, and send HTTP requests directly to `/api/playtests/v1/batches/`.
- **Reader (`PlaytestMembership(role="reader")`):** Authenticated user allowed to view and export runs for explicitly assigned projects only.
- **Reviewer (`PlaytestMembership(role="reviewer")`):** Authenticated reader who can also record and edit `PlaytestDecision` notes for assigned projects.
- **Maintainer (`PlaytestMembership(role="maintainer")`):** Reviewer who can also create standard builds and rounds, open synthetic rounds and pause collection for assigned projects only. Opening or resuming a human round stays with the operator, whose contact appears on the frozen label. To stop a team's collection for good, an operator revokes or closes the round or disables the project; a maintainer cannot undo those. A team can still mislabel human testers as synthetic by distributing a synthetic build; operators should treat the role as partially trusted. No access to other projects, memberships, `/admin/`, server diagnostics or purges.
- **Project API token (`PlaytestAccessToken`):** Hash-only, expiring, revocable bearer token scoped to one project (`read`, `configure`, or `read_configure`). `configure` follows the same boundary as `maintainer` on collection controls: it cannot open or resume human rounds (`403 operator_required`) or control non-`standard-1` rounds (`404`).
- **Operator (`is_staff=True` + `playtests.manage_playtests`):** Manages projects, memberships, builds, and rounds in `/admin/` and views aggregate diagnostics on `/playtests/operations/`.
- **Host / infrastructure administrator:** Controls PostgreSQL, TLS certificates, the reverse proxy (`deploy/nginx.conf`), environment secrets, backups, and scheduled purge jobs.

## Trust boundaries

1. **Client ↔ Reverse proxy (Internet boundary):** Untrusted input. Any shipped build can be inspected or emulated. The reverse proxy terminates TLS, enforces per-IP rate limits, caps ingestion bodies at 64 KiB, and rejects slow clients before requests reach Gunicorn.
2. **Reverse proxy ↔ Gunicorn/Django (Loopback / private network boundary):** Compose publishes Gunicorn on host `127.0.0.1:8000` by default (`BIND_ADDRESS=127.0.0.1`); bare-metal deployments must set `GUNICORN_BIND=127.0.0.1:8000` so untrusted clients cannot bypass Nginx or spoof `X-Forwarded-Proto`.
3. **Public write-only ingestion ↔ Private authenticated review UI:** `/api/playtests/v1/batches/` is cookie-independent and write-only; knowing a `collection_id` never grants read access. `/playtests/` requires an active authenticated session and explicit project membership (`visible_to(user)`).
4. **Retention-bound database ↔ Long-lived logs and backups:** Telemetry expires after 6 calendar months. Access/error logs must not retain private URLs or `?tester=` query parameters (`Referrer-Policy: no-referrer`, `PlaytestPrivacyFilter`, Nginx `playtest_safe` + `crit` error logging on private routes), and database backups must be restored into quarantine and purged before reopening traffic.

## Key Ingestion Threats

### 1. `collection_id` is a public write key, not a secret

Every shipped game build embeds `collection_id`, `build_id`, `round_id`, and `adapter` in client-readable configuration (for example, `playtest-config.json` inside an itch.io WebGL export or desktop bundle). Anyone who downloads the game can extract those UUIDs in seconds.

Treat `collection_id` as a **public, write-only round address**, never as an authentication secret:

- Possession of `collection_id` allows submitting batches to that round while it is open and unpaused.
- Possession of `collection_id` **never** exposes existing runs, summaries, comments, or other rounds.

### 2. `Origin` is optional for non-browser clients (and forgeable by scripts)

By default, Playtest Lab enforces `PLAYTESTS_ALLOWED_ORIGINS` and `PlaytestRound.browser_origin` **only when an `Origin` header is present**. Requests without an `Origin` header (desktop/mobile game engines, native builds, or `curl`) bypass browser origin checks.

- **Web-only rounds (`require_browser_origin`):** For web-only builds such as itch.io WebGL exports, operators can enable `PlaytestRound.require_browser_origin = True` (default `False` so native engines keep working). When enabled, requests missing an `Origin` header are rejected (`403 origin_denied`).
- **Residual limit:** Browsers enforce `Origin` reliably, so `PLAYTESTS_ALLOWED_ORIGINS` + `browser_origin` + `require_browser_origin` blocks casual cross-site browser abuse from unauthorized web pages. Non-browser HTTP clients (`curl`, Python scripts) can still forge any `Origin` header, so origin checks are **not** cryptographic client authentication.

### 3. Fabricated telemetry (data poisoning)

Because `collection_id` is public and non-browser scripts can craft schema-valid JSON, an attacker can post synthetic runs into any open round:

- **Impact:** No data leak or privilege escalation, but fabricated runs can skew cohort metrics (completion rate, outcomes, timing) and mislead design decisions if taken at face value.
- **Operational mitigations:**
  - Keep `PLAYTESTS_COLLECTION_ENABLED=false` until a playtest is actively running, and leave rounds paused (`collection_paused=True`) outside scheduled test windows.
  - Keep round windows short (`max_round_open_days = 30`, or shorter for focused tests) and revoke (`collection_revoked_at`) compromised or finished rounds immediately.
  - Enable `require_browser_origin=True` for web-only builds and `comments_enabled=False` when free-text comments are not needed.
  - **Audited operator purge (remedy):** When fabricated runs contaminate a round, an operator can run the audited `purge_playtest_telemetry` command to delete a specific round, run, or tester's telemetry before its 6-month expiry. It releases the project's retained quota, preserves anonymized `PlaytestDecision` records (`evidence_run` becomes `NULL`), and records who purged what, when, and why without storing player data.
  - During review, treat telemetry as directional evidence: check sample sizes, partial coverage, capture gaps, and individual tester outliers, and record caveats in `PlaytestDecision.limitations`.

### 4. Quota flooding (denial of ingestion)

Each `PlaytestProject` has finite daily and retained ceilings (`max_project_events_per_day`, `max_project_payload_bytes_per_day`, `max_project_retained_events`, `max_project_retained_payload_bytes`). A script flooding a public `collection_id` can exhaust the project's daily quota, causing genuine players to receive `429 Retry-After: 86400` until the next UTC day, or fill its retained ceiling before the 6-month expiry (clients queue locally for up to 7 days, so brief disruptions recover, but sustained exhaustion drops data after queue TTL).

- **Mitigations (layered):**
  - **Edge per-IP throttling (`deploy/nginx.conf`):** `limit_req` at `2 req/s` (`burst=16`, at most `120/min` sustained per IP), `client_max_body_size 64k`, and 10 s body timeouts stop single-host floods before Django or PostgreSQL. Because the sustained per-IP edge limit (`120/min`) is 10× below the `1200/min` global circuit breaker, one IP stays below the global breaker in sustained traffic even by alternating across public collection IDs; the edge burst can briefly exceed that sustained rate. Edge-generated `413`, `429`, `502`, `503`, and `504` responses preserve exact-origin CORS headers (only for origins listed in `$playtest_cors_origin`, never `*`) so legitimate browser clients can read `413` to split oversized batches and `Retry-After` to back off.
  - **Admission and budget check before shared buckets (`apps/playtests/receiver.py`):** Cheap validation, `collection_id` lookup, `check_collection()` (paused/closed/revoked/wrong-origin), `round_id`/`build_id`/`adapter` matching, and checking whether the project has already exhausted its daily or retained budget all run **before** charging shared rate windows. Paused, closed, revoked, malformed, or new over-budget traffic never consumes shared global capacity. A matching stored receipt remains eligible without another budget charge.
  - **Project-first, then global rate windows (`apps/playtests/rates.py`):** Per-project (`120/min` default) is charged before the global circuit breaker (`1200/min` default), and `apps/playtests/policy.py` enforces `requests_global_per_minute > requests_per_project_per_minute` so a single abused project hits its own ceiling before approaching the shared global breaker. The first six requests/min per project have a guaranteed reservation even when the global breaker is full. Above that reservation, a full breaker rejects requests. For P projects the conservative admitted load is `min(120P, 1200 + 6P)` requests/min. Per-run windows (`12/min`, configurable burst `6`) bound single-run floods.
  - **Operator policy and project budgets:** `PLAYTESTS_INGESTION_LIMITS` may raise or lower rates, budgets and review limits within hard safety bounds; wire ceilings only tighten. Operators can override project rates/budgets in admin. E010 validates the effective global/project/reservation relationships; admission and atomic charging use the same project limits. See [policy](ingestion.md#operator-policy).
  - **Fast circuit breakers:** Pause (`collection_paused=True`) or permanently revoke (`collection_revoked_at`) an abused round in `/admin/`, or flip `PLAYTESTS_COLLECTION_ENABLED=false` globally. Because the global kill switch and paused-round status return `503` with `Retry-After` without touching shared rate windows, legitimate clients keep batches queued locally instead of permanently aborting runs and the per-project reservation remains available to other studios.
  - **Audited operator purge (remedy for quota flooding and player deletion requests):** If flooding fills a project's retained quota before the 6-month expiry—or a player submits a deletion request with their exported `tester_id`—an operator can run the audited `purge_playtest_telemetry` command targeting a round, run, or tester. It deletes the telemetry early, releases the project's retained quota counters under the project lock without altering the scheduled retention heartbeat, keeps anonymized design decisions, and logs only operator audit metadata (who/when/why, no player data).

### 5. Accidental PII in free-text comments, browser XSS, or logs

- **Comments:** `apps/playtests/comments.py` replaces emails, phone numbers, URLs, and UUIDs with `[redacted]` before storage and marks `PlaytestComment.redacted = True`, and comments are purged with the run. Regex redaction cannot catch arbitrary identifying prose (names, handles, locations); disable comments per round (`comments_enabled=False`) when free text is unnecessary.
- **Browser hardening (CSP):** Both Django (`apps.core.middleware.ContentSecurityPolicyMiddleware`) and `deploy/nginx.conf` send `Content-Security-Policy: default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'` alongside `X-Frame-Options: DENY` and `X-Content-Type-Options: nosniff`, adding defense in depth against XSS and clickjacking on review pages that display tester-supplied text.
- **HTTP and proxy logs:** Private review pages and `config/settings.py` emit `Referrer-Policy: no-referrer`, preventing browsers from leaking `/playtests/.../?tester=<uuid>` in `Referer` headers on static or follow-up requests. `deploy/nginx.conf` omits query strings and `$http_referer` globally (`log_format playtest_safe`), disables access logging on `/playtests/`, `/api/playtests/`, and `/admin/playtests/` (`map $uri $playtest_loggable` + `access_log off`), disables missing-file logs (`log_not_found off`), and restricts `error_log` to `crit` so Nginx never writes per-request `Referer` headers on upstream or file errors. Inside Python, `PlaytestPrivacyFilter` scrubs `/playtests/`, `/api/playtests/`, and `/admin/playtests/` paths, referrers, and tracebacks on all Django and Gunicorn HTTP loggers.

## Non-goals and Residual Risks

- **No client attestation / DRM:** Cryptographically proving that a batch came from an unmodified game binary requires accounts, attestation services, or platform SDK lock-in that conflict with Playtest Lab's account-free, self-hostable design.
- **Coordinated many-IP floods and volumetric DDoS:** While the `2 req/s` per-IP Nginx limit prevents any single IP from reaching the `1200/min` global circuit breaker, a coordinated flood distributed across many IPs targeting multiple active projects simultaneously can still saturate individual project budgets or reach the global `1200/min` breaker. The global breaker cannot deny another project its first six requests/min, but distributed traffic can exhaust that project's own reservation/budgets, saturate shared overflow, or overwhelm connections and CPU before admission. Adding many public projects also raises the reserve's worst-case load. Mitigating these risks requires upstream CDN/WAF controls, capacity sized to the documented bound, and pausing or revoking targeted rounds.
- **Compromised host or database administrator:** Anyone with shell or superuser PostgreSQL access can read stored runs until they are purged. Protect hosts, TLS keys, and encrypted backups accordingly (see [deploy/README.md](../deploy/README.md)).

Player erasure requests require `purge_playtest_telemetry --tester ... --reason player_request`. The hash-only round ledger blocks subsequent uploads with terminal `410 tester_erased` before rate charging and is rechecked under the project lock. Deletion waits for in-flight ingestion and refreshes tester runs so newly committed evidence is removed. Indexed tester digests let scheduled purge and restore application match without scanning every tester. Export the latest ledger separately and reapply it in quarantine after a restore; run/round purges for other reasons have no restore-durable ledger and need explicit reapplication. Ledger digests remain round-scoped and expire with the documented retention policy.

The shared offline/runtime/import contract rejects NUL in all parsed string values and keys with `400 invalid_json` at the HTTP edge, before admission or storage. Missing/stale/failed derived summaries are unavailable rather than zero-valued observations, including in filtered cohort coverage and exports; reviewers must still assess sample size and capture gaps.


## Developer configuration API

`/api/playtests/v1/projects/<project>/` is separate from upload-only collection. Only an opaque high-entropy bearer credential authenticates it; browser cookies and collection IDs are ignored. Credentials are stored as SHA-256 digests, expire, can be revoked and grant read/configure access to exactly one project. The local operator provisions them with `playtest_access`; the secret goes once to a new private file. No remote credential-provisioning or cross-project administration endpoint is exposed.

Configuration requests are closed, size/depth bounded JSON, reuse the panel/model validation and serialize apply per project. Only declarative standard telemetry is configurable: manifests cannot install Python, templates or adapters. Dry-run writes nothing and actual apply revalidates under lock. New rounds remain paused until an explicit collection-control request. Credentials cannot override server-wide collection or readiness policy.

Read access returns bounded aggregate reports with the same expiration and unavailable-summary handling as the panel; it does not grant unbounded raw-event exports. All API responses disable caching/indexing, and private API logging filters cover these routes. The CLI bounds response bodies, rejects redirects and does not print HTTP exception text or secret values. The operator must distribute credentials privately and should issue separate scopes for automation that only reads reports. See [the workflow](agent-workflow.md).

## Data label: what it proves

Each scheduled standard round publishes a machine-readable declaration and readable page. The SDK retains its SHA-256 in the local export; an offline verifier checks declarations with the server validators. It checks the player's own editable record of the Playtest Lab channel, not other SDKs, actual server storage/deletion, backups, operator identity or legal compliance. Omitted local history is disclosed as a partial check. Hashes identify content, not authorship; unsigned labels have no public history. See [format, commands and complete limits](data-label.md).
