# Threat Model & Data Integrity

Playtest Lab is designed to be self-hosted or operated on behalf of independent studios, schools, and game jams without collecting player accounts, emails, or device fingerprints. That zero-PII, opt-in posture shapes what the server can and cannot guarantee—especially at the public ingestion endpoint.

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
- **Reviewer (`PlaytestMembership(role="reviewer")`):** Authenticated reader who can also record `PlaytestDecision` notes for assigned projects.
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
  - During review, treat telemetry as directional evidence: check sample sizes, partial coverage, capture gaps, and individual tester outliers, and record caveats in `PlaytestDecision.limitations`.

### 4. Quota flooding (denial of ingestion)

Each `PlaytestProject` has finite daily and retained ceilings (`max_project_events_per_day`, `max_project_payload_bytes_per_day`, `max_project_retained_events`, `max_project_retained_payload_bytes`). A script flooding a public `collection_id` can exhaust the project's daily quota, causing genuine players to receive `429 Retry-After: 86400` until the next UTC day (clients queue locally for up to 7 days, so brief disruptions recover, but sustained daily exhaustion drops data after queue TTL).

- **Mitigations (layered):**
  - **Edge per-IP throttling (`deploy/nginx.conf`):** `limit_req` at `4 req/s` (`burst=16`) per IP, `client_max_body_size 64k`, and 10 s body timeouts stop single-host floods before Django or PostgreSQL. Keep `requests_global_per_minute` above any single project's ceiling and size it relative to your per-IP edge limit and expected concurrent studios so one IP or one project cannot starve other tenants.
  - **Admission before shared buckets (`apps/playtests/receiver.py`):** Cheap validation, `collection_id` lookup, `check_collection()` (paused/closed/revoked/wrong-origin), and `round_id`/`build_id`/`adapter` matching all run **before** charging any rate window. Paused, closed, revoked, or malformed traffic never consumes project or global buckets.
  - **Project-first, then global rate windows (`apps/playtests/rates.py`):** Per-project (`120/min` default) is charged before the global circuit breaker (`240/min` default), and `apps/playtests/policy.py` enforces `requests_global_per_minute > requests_per_project_per_minute` so a single abused project hits its own ceiling before exhausting the shared global circuit breaker. Per-run windows (`12/min`, burst `6`) bound single-run floods.
  - **Operator-tightened policy limits (`PLAYTESTS_INGESTION_LIMITS`):** Operators can lower rate and quota ceilings per deployment via JSON env configuration (validated at WSGI startup in `config/wsgi.py` and by `manage.py check` with `playtests.E010`; overrides can only tighten below `contracts/playtests/v1/limits.json` and must keep `requests_global_per_minute > requests_per_project_per_minute`).
  - **Fast circuit breakers:** Pause (`collection_paused=True`) or permanently revoke (`collection_revoked_at`) an abused round in `/admin/`, or flip `PLAYTESTS_COLLECTION_ENABLED=false` globally. Because the global kill switch and paused-round status return `503` with `Retry-After` without touching shared rate windows, legitimate clients keep batches queued locally instead of permanently aborting runs while other studios stay unaffected.

### 5. Accidental PII in free-text comments or logs

- **Comments:** `apps/playtests/comments.py` replaces emails, phone numbers, URLs, and UUIDs with `[redacted]` before storage and marks `PlaytestComment.redacted = True`, and comments are purged with the run. Regex redaction cannot catch arbitrary identifying prose (names, handles, locations); disable comments per round (`comments_enabled=False`) when free text is unnecessary.
- **HTTP and proxy logs:** Private review pages and `config/settings.py` emit `Referrer-Policy: no-referrer`, preventing browsers from leaking `/playtests/.../?tester=<uuid>` in `Referer` headers on static or follow-up requests. `deploy/nginx.conf` omits query strings and `$http_referer` globally (`log_format playtest_safe`), disables access logging on `/playtests/`, `/api/playtests/`, and `/admin/playtests/` (`map $uri $playtest_loggable` + `access_log off`), disables missing-file logs (`log_not_found off`), and restricts `error_log` to `crit` so Nginx never writes per-request `Referer` headers on upstream or file errors. Inside Python, `PlaytestPrivacyFilter` scrubs `/playtests/`, `/api/playtests/`, and `/admin/playtests/` paths, referrers, and tracebacks on all Django and Gunicorn HTTP loggers.

## Non-goals and Residual Risks

- **No client attestation / DRM:** Cryptographically proving that a batch came from an unmodified game binary requires accounts, attestation services, or platform SDK lock-in that conflict with Playtest Lab's zero-PII, self-hostable design.
- **Distributed volumetric DDoS:** Large botnets rotating across many IPs exceed single-host Nginx `limit_req` and require upstream CDN/WAF or ISP-level mitigation.
- **Compromised host or database administrator:** Anyone with shell or superuser PostgreSQL access can read stored runs until they are purged. Protect hosts, TLS keys, and encrypted backups accordingly (see [deploy/README.md](../deploy/README.md)).
