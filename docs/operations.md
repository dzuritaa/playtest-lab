# Operations Guide

This guide covers configuring, deploying, monitoring, maintaining, upgrading, and troubleshooting standalone Playtest Lab.

For PostgreSQL backup (`pg_dump`), quarantine restore, and reverse-proxy edge configuration, see [deploy/README.md](../deploy/README.md) and [deploy/nginx.conf](../deploy/nginx.conf). For migrating an existing instance from `gtc-web`, see [docs/upgrading-from-gtc-web.md](upgrading-from-gtc-web.md).

## Environment variables

Every variable below is read by `config/settings.py`, `config/gunicorn.conf.py`, or `docker-compose.yml` and documented in [.env.example](../.env.example).

### Core Django and security

| Variable | Default | Notes |
|---|---|---|
| `DJANGO_ENV` | `""` (`production` in Docker) | Set `development` locally so `config/settings.py` reads `.env`. When `production`, `.env` on disk is ignored. |
| `DJANGO_SECRET_KEY` | Required when `DJANGO_DEBUG=false` | Startup fails (`ImproperlyConfigured`) if empty, `< 32` chars, `< 5` unique chars, prefixed with `dev-`, or containing `insecure`, `change-me`, `changeme`, or `replace-with`. Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `DJANGO_DEBUG` | `false` | Fail-closed. Enable only in local development. |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,testserver` in debug/test; empty in prod | Comma-separated hostnames. Required in production. |
| `PUBLIC_BASE_URL` | `http://localhost:8000` in debug/test; empty in prod | Canonical public URL; if `https://...`, its origin becomes the default `CSRF_TRUSTED_ORIGINS`. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Origin of `PUBLIC_BASE_URL` if `https://` | Comma-separated trusted HTTPS origins for CSRF checks. Blank values fall back to the HTTPS origin of `PUBLIC_BASE_URL`. |
| `DJANGO_SECURE_SSL_REDIRECT` | `true` when hardened | Redirects HTTP to HTTPS. Exempts `/healthz/` and `/readyz/`. |
| `DJANGO_SESSION_COOKIE_SECURE` | `true` when hardened | Marks session cookies `Secure`. |
| `DJANGO_CSRF_COOKIE_SECURE` | `true` when hardened | Marks CSRF cookies `Secure`. |
| `DJANGO_SECURE_HSTS_SECONDS` | `31536000` when hardened, `0` in debug/test | HSTS max-age in seconds. |
| `DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS` | `true` when HSTS > 0 | Adds `includeSubDomains` to HSTS. |
| `DJANGO_SECURE_HSTS_PRELOAD` | `true` when HSTS > 0 | Adds `preload` to HSTS. |
| `DJANGO_SECURE_PROXY_SSL_HEADER` | `HTTP_X_FORWARDED_PROTO,https` when hardened | Format `HEADER_NAME,value`. Only network isolation (`BIND_ADDRESS=127.0.0.1` + reverse proxy overwriting `X-Forwarded-Proto`) shields this header from spoofing—`GUNICORN_FORWARDED_ALLOW_IPS` does not. Set empty string (`DJANGO_SECURE_PROXY_SSL_HEADER=`) whenever Gunicorn is reachable without a TLS proxy. |
| `DJANGO_LOG_LEVEL` | `INFO` | Root logger level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

*"Hardened" means `DJANGO_DEBUG=false` outside `manage.py test`.*

### Database and web server

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | Unset (SQLite `db.sqlite3`) | PostgreSQL connection URL in production, e.g. `postgres://playtest:<password>@db:5432/playtest_lab`. |
| `POSTGRES_DB` | `playtest_lab` | Used by `docker-compose.yml`. |
| `POSTGRES_USER` | `playtest` | Used by `docker-compose.yml`. |
| `POSTGRES_PASSWORD` | Required in Compose | No insecure fallback in `docker-compose.yml`. |
| `BIND_ADDRESS` | `127.0.0.1` | Host interface bound by Compose `web` service (keep loopback behind a reverse proxy). |
| `WEB_PORT` | `8000` | Host port bound by Compose `web` service. |
| `GUNICORN_BIND` | `0.0.0.0:8000` | Bind address inside the container/process. |
| `GUNICORN_WORKERS` | `2` | Gunicorn worker count. |
| `GUNICORN_TIMEOUT` | `30` | Gunicorn worker timeout in seconds. |
| `GUNICORN_GRACEFUL_TIMEOUT` | `30` | Gunicorn graceful shutdown timeout in seconds. |
| `GUNICORN_KEEPALIVE` | `5` | Gunicorn keep-alive timeout in seconds. |
| `GUNICORN_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Trusted proxy IP/CIDR for Gunicorn's forwarded-header parsing (`wsgi.url_scheme`/`REMOTE_ADDR`). Never use `*` on an exposed port. When host Nginx proxies to Docker Compose's `web` container, set this to the Docker bridge gateway IP/subnet (for example `172.16.0.0/12` or the Compose network gateway), because bridge NAT replaces `127.0.0.1`. |

### Telemetry and retention

| Variable | Default | Notes |
|---|---|---|
| `PLAYTESTS_COLLECTION_ENABLED` | `false` | Global ingestion kill switch. Keep `false` until TLS, proxy limits, and purge scheduling are verified. |
| `PLAYTESTS_ALLOWED_ORIGINS` | `""` | Comma-separated exact HTTPS origins permitted to POST batches (no paths, trailing slashes, or wildcards), e.g. `https://html-classic.itch.zone`. Validated at startup by `apps/playtests/checks.py` (`playtests.E001`). |
| `PLAYTESTS_OPERATOR_NAME` | `Playtest Lab operator` | Display name shown in review pages and permission messages. |
| `PLAYTESTS_INGESTION_LIMITS` | `{}` | Optional JSON object tightening contract/policy limits (for example `{"max_project_events_per_day": 10000}`). Must be a valid JSON object; `apps/playtests/policy.py` validates at startup that entries only tighten ceilings in `contracts/playtests/v1/limits.json`. |
| `MAINTENANCE_MAX_AGE_MINUTES` | `1500` | Max age (minutes) of the `purge_playtests` heartbeat before `/readyz/` returns `503 degraded` and `playtest_status --check` fails. Applies whenever collection is enabled **or** stored runs/testers exist; set `0` explicitly only to disable readiness retention checks. |
| `MAINTENANCE_INTERVAL_SECONDS` | `3600` | Interval (seconds) between purge cycles in the Compose `maintenance` service. |

## Deploying with Docker Compose

`docker-compose.yml` defines four services:

1. `db` — PostgreSQL 16 (`postgres:16-alpine`) with a `pg_isready` healthcheck and persistent `pgdata` volume.
2. `migrate` — builds the shared `playtest-lab:local` image once and runs `python manage.py migrate --noinput` once `db` is healthy.
3. `web` — reuses `playtest-lab:local` (non-root Gunicorn runtime built from `uv.lock`, excluding `.env*` and `contracts/playtests/evidence` via `.dockerignore`), bound to `127.0.0.1:8000` with a `/readyz/` healthcheck.
4. `maintenance` — reuses `playtest-lab:local` in an hourly loop running `purge_playtests --apply` (up to 20 bounded passes until complete) followed by `playtest_status --check` (logging a warning on failure while `/readyz/` reports `503 degraded`).

Start the stack:

```bash
cp .env.example .env
# Edit .env: set strong DJANGO_SECRET_KEY and POSTGRES_PASSWORD,
# DJANGO_DEBUG=false, DJANGO_ALLOWED_HOSTS, and PUBLIC_BASE_URL.
docker compose up -d --build
```

Create an initial superuser (operators need `is_staff=True` and `playtests.manage_playtests`, which superusers have):

```bash
docker compose exec web python manage.py createsuperuser
```

Place a TLS-terminating reverse proxy in front of `127.0.0.1:8000`. Use [deploy/nginx.conf](../deploy/nginx.conf) as the baseline for per-IP rate limits (`4 req/s` on ingestion, `5 req/m` on login), `64k` body cap, timeouts, `Referrer-Policy: no-referrer`, and privacy-safe logging (`log_format playtest_safe` without query strings or `$http_referer`, disabled access logs on private paths, and `crit` error logging). When host Nginx proxies into Docker Compose's `web` container, set `GUNICORN_FORWARDED_ALLOW_IPS` to the Docker bridge gateway IP/subnet (see [deploy/README.md](../deploy/README.md)).

### Local HTTP testing with Compose

Because Compose defaults to hardened HTTPS settings (`DJANGO_SECURE_SSL_REDIRECT=true`, secure cookies), override them in `.env` only for loopback local testing without a TLS proxy:

```dotenv
DJANGO_SECRET_KEY=<generated-48-char-random-key>
POSTGRES_PASSWORD=<generated-db-password>
DJANGO_DEBUG=false
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
PUBLIC_BASE_URL=http://localhost:8000
DJANGO_SECURE_SSL_REDIRECT=false
DJANGO_SESSION_COOKIE_SECURE=false
DJANGO_CSRF_COOKIE_SECURE=false
DJANGO_SECURE_HSTS_SECONDS=0
DJANGO_SECURE_PROXY_SSL_HEADER=
```

## Non-Docker deployment

Requires Python 3.11+, [`uv`](https://docs.astral.sh/uv/), PostgreSQL 16+, and a reverse proxy.

```bash
uv sync --frozen --no-dev
export DJANGO_ENV=production
export DJANGO_DEBUG=false
export DJANGO_SECRET_KEY="<random-secret>"
export DJANGO_ALLOWED_HOSTS="playtests.example.com"
export PUBLIC_BASE_URL="https://playtests.example.com"
export DATABASE_URL="postgres://playtest:<password>@127.0.0.1:5432/playtest_lab"

.venv/bin/python manage.py check --deploy --fail-level WARNING
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/gunicorn config.wsgi:application -c config/gunicorn.conf.py
```

Configure the hourly cron job documented in [deploy/README.md](../deploy/README.md#2-scheduled-retention-purge-6-month-expiry) so expired runs are physically purged and `/readyz/` stays green.

## Scheduled retention purge and management commands

Purge, reconcile and summary rebuild default to a dry-run and emit aggregate JSON without tester or run identifiers. `import_playtest_config` also defaults to a dry-run; its conflict errors can include IDs from the supplied export. See [Upgrading from gtc-web](upgrading-from-gtc-web.md).

### `purge_playtests`

Deletes runs whose `expires_at <= now` (only when their round's upload window has closed or been revoked), cascades sessions/events/comments/receipts, clears `PlaytestDecision.evidence_run`, removes orphan testers, releases retained budget counters (never daily counters), trims expired `PlaytestRateWindow` rows and `PlaytestTrafficHour` rows older than 14 days, and updates `MaintenanceHeartbeat(name="purge_playtests")`.

```bash
.venv/bin/python manage.py purge_playtests --dry-run
.venv/bin/python manage.py purge_playtests --apply --limit 25 --batch-size 1 --time-budget 15
```

- `--limit`: 1–1000 runs per invocation (default `25`).
- `--batch-size`: 1–10 runs per transaction (default `1`).
- `--time-budget`: > 0 up to 120 seconds before stopping new groups (default `15`).
- Exit code `0` when `complete=true`; exit code `1` if `--apply` finishes with remaining expired runs, blocked runs, or failures (repeat until `0`).

### `playtest_status`

Read-only JSON diagnostic snapshot (project/round counts, retention heartbeat/backlog, stored row counts, PostgreSQL table bytes, 24-hour traffic histogram).

```bash
.venv/bin/python manage.py playtest_status
.venv/bin/python manage.py playtest_status --check
```

`--check` exits non-zero if `retention.problems`, `last_failure_codes`, `expired_runs`, or `orphan_testers` are non-empty.

### `reconcile_playtest_budget`

Recalculates `PlaytestBudget.retained_events` and `retained_bytes` for one `PlaytestProject` UUID without deleting detail or changing daily counters. Run only after inspecting a dry-run and backing up.

```bash
.venv/bin/python manage.py reconcile_playtest_budget --project <PLAYTEST_PROJECT_UUID> --dry-run
.venv/bin/python manage.py reconcile_playtest_budget --project <PLAYTEST_PROJECT_UUID> --apply
```

### `rebuild_playtest_summaries`

Recomputes stale (or `--force` all) unexpired `PlaytestRun.summary` JSON payloads in bounded batches without opening collection.

```bash
.venv/bin/python manage.py rebuild_playtest_summaries --dry-run
.venv/bin/python manage.py rebuild_playtest_summaries --apply --limit 100 --time-budget 15
```

When using `--force` across multiple batches, pass `--after <next_after>` from the previous JSON output until `remaining == 0`.

## Health, readiness, and monitoring

- `GET /healthz/` — Liveness probe (`200 {"status": "ok"}`, `Cache-Control: no-store`). No database query.
- `GET /readyz/` — Readiness probe (`200 {"status": "ok", "problems": []}` or `503 {"status": "degraded", "problems": [...]}`). Runs `SELECT 1` and, if the database is reachable, calls `retention_problems()`:
  - `database_unavailable` — database connection or query failed.
  - `playtest_purge_stale` — no `purge_playtests` heartbeat or `last_run_at` / `last_success_at` older than `MAINTENANCE_MAX_AGE_MINUTES`.
  - `playtest_purge_failed` — the latest heartbeat recorded failure codes.
  - `playtest_retention_backlog` — runs exist with `expires_at <= now - MAINTENANCE_MAX_AGE_MINUTES`.
- `GET /playtests/operations/` — Authenticated operator-only JSON endpoint returning the same aggregate snapshot as `playtest_status`.

Both `/healthz/` and `/readyz/` are exempt from `SECURE_SSL_REDIRECT` so local container and load-balancer HTTP probes succeed.

## Backups and restore

Backups must stay encrypted, private, and aligned with the 6-month retention window. Restoring a backup can resurrect runs that expired since the dump was taken; **always restore into a quarantined environment with `PLAYTESTS_COLLECTION_ENABLED=false` and purge expired runs before reopening traffic.**

See [deploy/README.md](../deploy/README.md#3-postgresql-backup-and-restore) for the exact `pg_dump`, `pg_restore`, migration, and quarantine purge commands.

## Upgrades

1. Pause traffic or verify that the target release preserves wire compatibility with all active rounds (see [docs/versioning.md](versioning.md)).
2. Take a PostgreSQL backup ([deploy/README.md](../deploy/README.md#backup-pg_dump)).
3. Pull the new code and rebuild (`docker compose build` or `uv sync --frozen --no-dev`).
4. Run `manage.py check --deploy --fail-level WARNING` and `manage.py migrate --noinput`.
5. Rebuild static files (`manage.py collectstatic --noinput`; automatic in Docker image builds).
6. If any adapter bumped `SUMMARY_VERSION`, run `manage.py rebuild_playtest_summaries --apply` in bounded batches until `remaining == 0`.
7. Confirm `/readyz/` returns `200 OK` and `manage.py playtest_status --check` succeeds.

If you are migrating an existing deployment or live game client from `gtc-web`, follow [docs/upgrading-from-gtc-web.md](upgrading-from-gtc-web.md) instead of running `migrate` against a `gtc-web` dump.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Startup fails with `ImproperlyConfigured: DJANGO_SECRET_KEY ...` | `DJANGO_DEBUG` is `false` and key is missing, short, or uses a placeholder (`dev-*`, `change-me`, `replace-with`, `insecure`). | Generate a 48+ char random secret and set `DJANGO_SECRET_KEY` in the runtime environment. |
| `/readyz/` returns `503` with `playtest_purge_stale` | Collection is enabled **or** stored runs/testers exist, and `purge_playtests --apply` has not completed within `MAINTENANCE_MAX_AGE_MINUTES` (default `1500`). | Check the `maintenance` container logs or host cron, then run `manage.py purge_playtests --apply` until `complete=true`. |
| Startup or `manage.py check` fails with `playtests.E001` | An entry in `PLAYTESTS_ALLOWED_ORIGINS` is not an exact `https://host[:port]` origin (for example, trailing slash, path, `http://`, or wildcard). | Fix `PLAYTESTS_ALLOWED_ORIGINS` to contain only exact HTTPS origins such as `https://html-classic.itch.zone`. |
| `purge_playtests` reports `accounting_mismatch` | `PlaytestBudget` retained counters drifted below the runs being purged. | Run `manage.py reconcile_playtest_budget --project <uuid> --dry-run`, inspect, back up, then `--apply`, and re-run `purge_playtests --apply`. |
| `purge_playtests` reports `blocked_runs > 0` | A run expired while its round's upload window has not ended or been revoked. | Inspect the round dates in `/admin/` and close or revoke the round before retrying purge. |
| Ingestion returns `503 collection_paused` | `PLAYTESTS_COLLECTION_ENABLED=false`, project disabled/archived, round is draft/paused, or current time is before `opened_at`. | Enable the global flag, enable the project, open the round, and uncheck `collection_paused`. |
| Ingestion returns `403 origin_denied` | Request `Origin` is missing from `PLAYTESTS_ALLOWED_ORIGINS` or does not exactly match `PlaytestRound.browser_origin` (must be `https://host[:port]` with no path or trailing slash). | Add the exact origin to `PLAYTESTS_ALLOWED_ORIGINS` and create/configure a round with that exact `browser_origin`. |
| Ingestion returns `404 collection_unavailable` | Unknown `collection_id`, or `build_id` / `round_id` / `adapter` in the payload does not match the configured round. | A ruleset mismatch instead returns `422 unsupported_version`. Verify the client's embedded UUIDs and adapter against the round configuration in `/playtests/projects/<id>/rounds/<id>/`. |
| Review page warns that runs need their summary rebuilt | Stored `run.summary_version` differs from the adapter's current `SUMMARY_VERSION` (GET requests never replay events on the fly). | Run `manage.py rebuild_playtest_summaries --apply` until `remaining == 0`. |
