# Operations Guide

This guide covers configuring, deploying, monitoring, maintaining, upgrading, and troubleshooting standalone Playtest Lab.

For PostgreSQL backup (`pg_dump`), quarantine restore, and reverse-proxy edge configuration, see [deploy/README.md](../deploy/README.md) and [deploy/nginx.conf](../deploy/nginx.conf).

## Quickstart de producción (6 variables)

- **VPS (Docker Compose + Caddy `--profile tls`):** define `DJANGO_SECRET_KEY`, `POSTGRES_PASSWORD`, `PUBLIC_BASE_URL`, `PUBLIC_DOMAIN`, `PLAYTESTS_OPERATOR_NAME` y `PLAYTESTS_OPERATOR_CONTACT` en `.env`, y ejecuta `docker compose --profile tls up -d --build`. Caddy gestiona TLS automático con Let's Encrypt; `PUBLIC_BASE_URL` deriva `DJANGO_ALLOWED_HOSTS` y `DJANGO_CSRF_TRUSTED_ORIGINS`.
- **PaaS single-container (Railway / Render / Fly.io):** despliega usando [railway.toml](../railway.toml) o [render.yaml](../render.yaml) con `DJANGO_SECRET_KEY`, `DATABASE_URL`, `PUBLIC_BASE_URL`, `PLAYTESTS_OPERATOR_CONTACT`, `PLAYTESTS_AUTO_MIGRATE=true` y `PLAYTESTS_EMBEDDED_MAINTENANCE=true`. El entrypoint (`config/entrypoint.sh`) corre migraciones al arranque y mantiene el ciclo de purga/resúmenes en segundo plano con `--advisory-lock` (seguro en múltiples réplicas PostgreSQL) y apagado limpio en `SIGTERM`.
- **PgBouncer / Neon / Supabase (transaction poolers):** desactiva timeouts de arranque y conexiones persistentes con `DJANGO_CONN_MAX_AGE=0`, `DJANGO_DB_LOCK_TIMEOUT_MS=0` y `DJANGO_DB_STATEMENT_TIMEOUT_MS=0`.
- **Builds alojados (`PLAYTESTS_BUILD_ROOT` y `PLAYTESTS_X_ACCEL_REDIRECT`):** monta un volumen privado escribible por el UID del contenedor (`10001` en Docker) y apunta `PLAYTESTS_BUILD_ROOT=/app/private-builds` (`manage.py check --deploy` alerta con `playtests.W004` si no es escribible). Si usas Nginx frente a Gunicorn, opcionalmente configura `PLAYTESTS_X_ACCEL_REDIRECT=/_internal/builds` para descargar archivos mediante `X-Accel-Redirect`.

## Environment variables

Every variable below is read by `config/settings.py`, `config/gunicorn.conf.py`, or `docker-compose.yml` and documented in [.env.example](../.env.example).

### Core Django and security

| Variable | Default | Notes |
|---|---|---|
| `DJANGO_ENV` | `""` (`production` in Docker) | Export `DJANGO_ENV=development` in your shell so `config/settings.py` reads `.env` (setting it only inside `.env` does not trigger loading `.env`). When `production`, `.env` on disk is ignored. |
| `DJANGO_SECRET_KEY` | Required when `DJANGO_DEBUG=false` | Startup fails (`ImproperlyConfigured`) if empty, `< 32` chars, `< 5` unique chars, prefixed with `dev-`, or containing `insecure`, `change-me`, `changeme`, or `replace-with`. Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. |
| `DJANGO_DEBUG` | `false` | Fail-closed. Enable only in local development. |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,testserver` in debug/test; auto-derived from `PUBLIC_BASE_URL` in prod | Comma-separated hostnames. If both `DJANGO_ALLOWED_HOSTS` and `PUBLIC_BASE_URL` are empty while `DJANGO_DEBUG=false`, startup and `manage.py check` fail fast with `playtests.E013`. |
| `PUBLIC_BASE_URL` | `http://localhost:8000` in debug/test; empty in prod | Canonical public URL; if `https://...`, its origin becomes the default `CSRF_TRUSTED_ORIGINS`. |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Origin of `PUBLIC_BASE_URL` if `https://` | Comma-separated trusted HTTPS origins for CSRF checks. Blank values fall back to the HTTPS origin of `PUBLIC_BASE_URL`. |
| `DJANGO_SECURE_SSL_REDIRECT` | `true` when hardened | Redirects HTTP to HTTPS. Exempts `/healthz/` and `/readyz/`. |
| `DJANGO_SESSION_COOKIE_SECURE` | `true` when hardened | Marks session cookies `Secure`. |
| `DJANGO_CSRF_COOKIE_SECURE` | `true` when hardened | Marks CSRF cookies `Secure`. |
| `DJANGO_SECURE_HSTS_SECONDS` | `31536000` when hardened, `0` in debug/test | HSTS max-age in seconds. |
| `DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS` | `false` | Opt in only after every subdomain supports HTTPS. |
| `DJANGO_SECURE_HSTS_PRELOAD` | `false` | Opt in only after reviewing preload eligibility and the long-lived browser commitment. |
| `DJANGO_SECURE_PROXY_SSL_HEADER` | `HTTP_X_FORWARDED_PROTO,https` when hardened | Format `HEADER_NAME,value`. Only network isolation (`BIND_ADDRESS=127.0.0.1` + reverse proxy overwriting `X-Forwarded-Proto`) shields this header from spoofing—`GUNICORN_FORWARDED_ALLOW_IPS` does not. Set empty string (`DJANGO_SECURE_PROXY_SSL_HEADER=`) whenever Gunicorn is reachable without a TLS proxy. |
| `DJANGO_LOG_LEVEL` | `INFO` | Root logger level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

HSTS still protects the configured host by default. Subdomain coverage and preload are separate opt-ins: automatically enabling them can make other subdomains inaccessible or commit the domain to browser preload lists. Set both flags to `true` only when the whole domain is ready; adding the preload header does not itself submit a domain. CI explicitly enables both flags for its warning-free `check --deploy` profile. Django deploy checks warn while these flags remain disabled; evaluate those warnings for your deployment.

*"Hardened" means `DJANGO_DEBUG=false` outside `manage.py test`.*

### Database and web server

| Variable | Default | Notes |
|---|---|---|
| `DATABASE_URL` | Unset (discrete `POSTGRES_*`/`PG*`, or SQLite in dev/test) | PostgreSQL connection URL in production, e.g. `postgres://playtest:<password>@db:5432/playtest_lab`. Takes precedence over discrete PostgreSQL variables. |
| `DJANGO_ALLOW_SQLITE` | `false` when hardened | Hardened startup (`DJANGO_DEBUG=false` outside `manage.py test`) refuses to fall back to SQLite unless `DJANGO_ALLOW_SQLITE=true` is explicitly set. SQLite lacks PostgreSQL row-lock guarantees; use only for single-process local evaluation. |
| `DJANGO_CONN_MAX_AGE` | `60` (`0` in test/migrate) | PostgreSQL persistent connection age in seconds (`>= 0`; `CONN_HEALTH_CHECKS=True` is enabled automatically for PostgreSQL). Set `0` behind PgBouncer / Neon / Supabase transaction poolers. Invalid or negative values fail startup with `ImproperlyConfigured`. |
| `DJANGO_DB_LOCK_TIMEOUT_MS` | `2000` (`0` in test/migrate) | Web-side PostgreSQL `lock_timeout` in milliseconds (`0` disables; required for PgBouncer / Neon / Supabase transaction poolers). Lock contention maps `LockNotAvailable` to HTTP `503` with `Retry-After` instead of stalling Gunicorn workers. |
| `DJANGO_DB_STATEMENT_TIMEOUT_MS` | `10000` (`0` in test/migrate) | Web-side PostgreSQL `statement_timeout` in milliseconds (`0` disables; required for PgBouncer / Neon / Supabase transaction poolers). |
| `POSTGRES_DB` / `PGDATABASE` | `playtest_lab` in Compose | PostgreSQL database name. Used by `docker-compose.yml` and as a discrete database setting in `config/settings.py` when `DATABASE_URL` is unset (avoids URL-encoding passwords). |
| `POSTGRES_USER` / `PGUSER` | `playtest` in Compose | PostgreSQL user name (Compose and discrete `config/settings.py` fallback). |
| `POSTGRES_PASSWORD` / `PGPASSWORD` | Required in Compose | PostgreSQL password (no insecure fallback in `docker-compose.yml`; also read by `config/settings.py` when `DATABASE_URL` is unset). |
| `POSTGRES_HOST` / `PGHOST` | Unset (`db` in Compose) | PostgreSQL hostname when configuring PostgreSQL with discrete variables instead of `DATABASE_URL`. |
| `POSTGRES_PORT` / `PGPORT` | `5432` | PostgreSQL port when configuring PostgreSQL with discrete variables instead of `DATABASE_URL`. |
| `BIND_ADDRESS` | `127.0.0.1` | Host interface bound by Compose `web` service (keep loopback behind a reverse proxy). |
| `PLAYTEST_LAB_IMAGE` | `playtest-lab` | Compose image repository shared by `migrate`, `web`, and `maintenance` (for example `ghcr.io/dzuritaa/playtest-lab` for published releases). |
| `PLAYTEST_LAB_IMAGE_TAG` | `local` | Compose image tag shared by `migrate`, `web`, and `maintenance`; set a release-specific tag for deployment. |
| `PLAYTEST_LAB_PULL_POLICY` | `never` | Compose image pull policy for `web` and `maintenance` (`missing` when pulling a published `PLAYTEST_LAB_IMAGE`). |
| `PLAYTESTS_REFERENCE_GAMES` | `false` | Docker build argument (`ARG`) controlling whether optional Awakening / Lane Heroes reference adapters remain in the built image. Rebuild the image when changing this flag and configure `PLAYTESTS_ADAPTER_REGISTRIES` separately. |
| `WEB_PORT` | `8000` | Host port bound by Compose `web` service. |
| `PORT` | Unset (`8000` fallback) | Standard container platform port. Used as `0.0.0.0:$PORT` by `config/gunicorn.conf.py` when `GUNICORN_BIND` is unset or empty. |
| `GUNICORN_BIND` | `0.0.0.0:$PORT` or `0.0.0.0:8000` | Explicit bind address inside the container/process; overrides `PORT`. |
| `GUNICORN_WORKERS` | `2` | Gunicorn worker count. |
| `GUNICORN_TIMEOUT` | `30` | Gunicorn worker timeout in seconds. |
| `GUNICORN_GRACEFUL_TIMEOUT` | `30` | Gunicorn graceful shutdown timeout in seconds. |
| `GUNICORN_KEEPALIVE` | `5` | Gunicorn keep-alive timeout in seconds. |
| `GUNICORN_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Trusted proxy IP/CIDR for Gunicorn's forwarded-header parsing (`wsgi.url_scheme`/`REMOTE_ADDR`). Never use `*` on an exposed port. When host Nginx proxies to Docker Compose's `web` container, set this to the Docker bridge gateway IP/subnet (for example `172.16.0.0/12` or the Compose network gateway), because bridge NAT replaces `127.0.0.1`. |

### Telemetry and retention

| Variable | Default | Notes |
|---|---|---|
| `PLAYTESTS_COLLECTION_ENABLED` | `false` | Global ingestion kill switch. Keep `false` until TLS, proxy limits, and purge scheduling are verified. |
| `PLAYTESTS_ALLOWED_ORIGINS` | `""` | Comma-separated exact HTTPS origins permitted to POST batches (no paths, trailing slashes, or wildcards), e.g. `https://html-classic.itch.zone`. Validated at WSGI startup (`config/wsgi.py`) and by `manage.py check` (`apps/playtests/checks.py`, `playtests.E001`). |
| `PLAYTESTS_OPERATOR_CONTACT` | empty | Public HTTPS or mailto URL for private deletion requests. Required at first opening of human `standard-1` rounds. Set it before exporting settings. Test the address and keep it working for the retention period. Already frozen labels cannot be updated. |
| `PLAYTESTS_OPERATOR_NAME` | `Playtest Lab operator` | Display name shown in review pages and permission messages. |
| `PLAYTESTS_INGESTION_LIMITS` | `{}` | JSON policy overrides: wire ceilings tighten only; server rate/budget/review policy may rise or fall within validated bounds. Defaults: 120/min per project, 1200/min global, 6/min reserved per project, run burst 6. Optional project rate/budget overrides are editable in operator admin. E010 validates bounds and global > project, reservation <= project, event <= body and page <= max-page invariants. Run `manage.py check --database default` after server policy changes to validate saved projects. See [policy keys, bounds and examples](ingestion.md#operator-policy). |
| `PLAYTESTS_ADAPTER_REGISTRIES` | `[]` | Optional JSON list or comma-separated list of external adapter registry JSON file paths or Python module paths exposing `REGISTRY_PATH` (for example `["/etc/playtest-lab/custom/registry.json"]` or `my_studio.adapters`). Validated eagerly at WSGI startup (`config/wsgi.py`) and `manage.py check` (`apps/playtests/checks.py`, `playtests.E011`): adds each registry-declared `django_app` and locale path automatically and checks cross-module summary-version uniqueness, `api_version`, module importability and `AdapterModule` protocol, non-empty rulesets, Draft 2020-12 schema compilation, fixture manifests, template libraries, and declared templates. |
| `MAINTENANCE_MAX_AGE_MINUTES` | `1500` | Max age (minutes, integer `>= 0`) of the `purge_playtests` heartbeat and of expired runs before `/readyz/` returns `503 degraded`, `playtest_status --check` fails, and batch ingestion pauses with `503 collection_paused` (`Retry-After: 120`). Applies whenever collection is enabled **or** stored runs/testers exist; set `0` explicitly only to disable readiness retention checks. Invalid or negative values fail startup with `ImproperlyConfigured`. |
| `MAINTENANCE_INTERVAL_SECONDS` | `3600` | Interval (seconds) between purge cycles in the Compose `maintenance` service. |
| `PURGE_LIMIT` | `25` | Runs per `purge_playtests --apply` pass in the Compose `maintenance` service (`1`–`1000`). |
| `PURGE_BATCH_SIZE` | `1` | Runs per transaction in each Compose purge pass (`1`–`10`). |
| `PURGE_TIME_BUDGET` | `15` | Per-pass time budget in seconds in Compose (`> 0` up to `120`). |
| `PURGE_MAX_PASSES` | `20` | Maximum `purge_playtests --apply` passes per maintenance cycle in Compose. |
| `SUMMARY_LIMIT` | `100` | Maximum runs per bounded summary pass. |
| `SUMMARY_TIME_BUDGET` | `15` | Seconds per bounded summary pass. |
| `SUMMARY_MAX_PASSES` | `20` | Maximum summary rebuild passes per maintenance cycle; bounded by `SUMMARY_LIMIT` and `SUMMARY_TIME_BUDGET`. |
| `PLAYTESTS_AUTO_MIGRATE` | `false` | Container entrypoint (`config/entrypoint.sh`) opt-in: runs `python manage.py migrate --noinput` before starting Gunicorn. Useful for single-container PaaS deploys; leave `false` with Docker Compose. |
| `PLAYTESTS_EMBEDDED_MAINTENANCE` | `false` | Container entrypoint (`config/entrypoint.sh`) opt-in: runs `python manage.py playtest_maintenance --loop --advisory-lock` alongside Gunicorn and forwards `SIGTERM`/`SIGINT` cleanly. Leave `false` when running a dedicated `maintenance` service or cron. |
| `PLAYTESTS_BUILD_ROOT` | `""` (disabled) | Private filesystem directory outside the web root for storing opt-in round desktop build archives (`.zip`, up to 256 MiB per archive, 1 GiB per project). Requires per-project `allow_build_hosting=True` and non-local mode. `manage.py check --deploy` emits `playtests.W004` if missing or not writable by the runtime UID (`10001` in Docker). |
| `PLAYTESTS_X_ACCEL_REDIRECT` | `""` (disabled) | Optional internal Nginx `X-Accel-Redirect` location prefix (for example `/_internal/builds`) to offload gated build-archive downloads from Gunicorn workers to the reverse proxy. When unset, Django streams archives directly via `FileResponse`. |

### Self-service studios (Cloud) and SMTP

Required only when enabling optional public studio signup (see [docs/cloud.md](cloud.md)).

| Variable | Default | Notes |
|---|---|---|
| `PLAYTESTS_CLOUD_ENABLED` | `false` | Enables self-service studio signup, project creation, and maintainer confirmation of human rounds. Requires hardened production HTTPS (`DJANGO_DEBUG=false`, valid HTTPS `PUBLIC_BASE_URL` in `DJANGO_ALLOWED_HOSTS`, `DJANGO_SECURE_SSL_REDIRECT=true`, secure cookies), `PLAYTESTS_OPERATOR_CONTACT`, non-zero `MAINTENANCE_MAX_AGE_MINUTES`, and valid SMTP settings below. |
| `PLAYTESTS_CLOUD_MAX_PROJECTS` | `3` | Maximum projects a Cloud studio owner can create (`1`–`1000`). |
| `PLAYTESTS_CLOUD_MAX_PARTICIPANTS` | `100` | Maximum distinct participant limit per Cloud human round (`1`–`100000`). |
| `EMAIL_HOST` | `""` | Required SMTP hostname when `PLAYTESTS_CLOUD_ENABLED=true`. |
| `EMAIL_PORT` | `587` | SMTP port (`1`–`65535`). |
| `EMAIL_HOST_USER` | `""` | Optional SMTP username for authenticated relays. |
| `EMAIL_HOST_PASSWORD` | `""` | Optional SMTP password for authenticated relays. |
| `EMAIL_USE_TLS` | `true` | Use STARTTLS (`EMAIL_USE_TLS` and `EMAIL_USE_SSL` are mutually exclusive; exactly one must be `true` when Cloud is enabled). |
| `EMAIL_USE_SSL` | `false` | Use implicit TLS/SSL (for example on port `465`; mutually exclusive with `EMAIL_USE_TLS`). |
| `DEFAULT_FROM_EMAIL` | `""` | Required valid sender email address when `PLAYTESTS_CLOUD_ENABLED=true`. |

## Deploying with Docker Compose

`docker-compose.yml` defines four services:

1. `db` — PostgreSQL 16 (`postgres:16-alpine`) with a `pg_isready` healthcheck and persistent `pgdata` volume.
2. `migrate` — builds the shared `playtest-lab:${PLAYTEST_LAB_IMAGE_TAG:-local}` image once, disables healthchecks (`healthcheck: { disable: true }`) and DDL timeouts, and runs `python manage.py migrate --noinput` once `db` is healthy.
3. `web` — reuses `${PLAYTEST_LAB_IMAGE:-playtest-lab}:${PLAYTEST_LAB_IMAGE_TAG:-local}` (non-root Gunicorn runtime built from `uv.lock`, excluding `.env*` and `.mypy_cache` via `.dockerignore`), bound to `127.0.0.1:8000` with a `/healthz/` healthcheck and forwarding `GUNICORN_WORKERS`, `GUNICORN_TIMEOUT`, `GUNICORN_GRACEFUL_TIMEOUT`, `GUNICORN_KEEPALIVE`, `DJANGO_CONN_MAX_AGE`, and web DB timeouts.
4. `maintenance` runs `python manage.py playtest_maintenance --loop` hourly: bounded purge passes, cursor-based summary rebuilds and the shared retention readiness check. See the [command options](#playtest_maintenance). Pending or permanently failed summaries warn without failing readiness.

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

Place a TLS-terminating reverse proxy in front of `127.0.0.1:8000`. Use [deploy/nginx.conf](../deploy/nginx.conf) as the baseline for per-IP rate limits (`2 req/s` `burst=16` on ingestion, `5 req/m` on login), `64k` body cap, timeouts, exact-origin CORS on Nginx-generated ingestion errors (`413`, `429`, `502`, `503`, `504`—keep `$playtest_cors_origin` in sync with `PLAYTESTS_ALLOWED_ORIGINS` so browser clients can read `413` and split oversized batches), strict `Content-Security-Policy`, `Referrer-Policy: no-referrer`, and privacy-safe logging (`log_format playtest_safe` without query strings or `$http_referer`, disabled access logs on `/playtests/`, `/api/playtests/`, and `/admin/playtests/`, and `crit` error logging). When host Nginx proxies into Docker Compose's `web` container, set `GUNICORN_FORWARDED_ALLOW_IPS` to the Docker bridge gateway IP/subnet (see [deploy/README.md](../deploy/README.md)).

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
export GUNICORN_BIND="127.0.0.1:8000"

.venv/bin/python manage.py check --deploy --fail-level WARNING
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/gunicorn config.wsgi:application -c config/gunicorn.conf.py
```

Configure the hourly cron job documented in [deploy/README.md](../deploy/README.md#2-scheduled-retention-purge-6-month-expiry) so expired runs are physically purged and `/readyz/` stays green.

The default 30-second cohort cache uses Django’s per-process `LocMemCache`. With multiple workers, each process keeps its own cached cohort results. Operators who need shared caching can configure a shared Django cache backend through `CACHES`; no shared cache service is required by default.

## Run a shared instance for teams

One Playtest Lab instance can host multiple independent teams (for example, a course cohort or multi-team jam) without granting operator or admin access to any team.

### Managed container platform (PaaS) layout

Deploy from the tracked Git repository (a tagged release or CI-built image from the root `Dockerfile`)—**never deploy directly from a local workstation**, so local `.env` files, scratch artifacts, or uncommitted edits never reach production.

Run three managed components sharing the same database and environment:

1. **Web service** — runs the `Dockerfile` default Gunicorn command. `config/gunicorn.conf.py` binds `0.0.0.0:$PORT` automatically when the platform sets `PORT` (falling back to `0.0.0.0:8000`, with `GUNICORN_BIND` as override). Configure `python manage.py migrate --noinput` as the pre-deploy command so schema migrations complete before new workers receive traffic.
2. **Maintenance worker service** — runs `python manage.py playtest_maintenance --loop` using the same image and environment variables, with no public HTTP port. This keeps 6-month retention purges, erasure re-application, and summary rebuilds running continuously.
3. **Managed PostgreSQL** — PostgreSQL 16+ with encrypted automated backups aligned with the 6-month retention window.

Point the platform's container healthcheck at `/healthz/` (liveness only, no database query) so a transient retention delay does not cause restart loops. Keep `/readyz/` wired to external monitoring and alerting so operators are notified immediately if the database or retention heartbeat degrades (which also pauses ingestion automatically).

### Required environment and edge protection

Set at least these variables on both the web and maintenance services:

- `DJANGO_SECRET_KEY` — 48+ character random secret.
- `DATABASE_URL` — managed PostgreSQL connection URL.
- `PUBLIC_BASE_URL` — canonical `https://...` URL (also sets the default `CSRF_TRUSTED_ORIGINS`).
- `DJANGO_ALLOWED_HOSTS` — comma-separated public hostname(s).
- `PLAYTESTS_OPERATOR_NAME` and `PLAYTESTS_OPERATOR_CONTACT` — display name and monitored `https://` or `mailto:` contact required before opening any human `standard-1` round.
- `PLAYTESTS_COLLECTION_ENABLED` — keep `false` during initial setup; flip to `true` only after TLS, edge rate limits, and the maintenance worker are verified healthy.
- `PLAYTESTS_INGESTION_LIMITS` — lower per-project rates and quotas so a single noisy or misconfigured build cannot crowd out other teams, for example:
  `{"requests_per_project_per_minute": 30, "max_project_events_per_day": 10000, "max_project_retained_events": 100000, "max_project_retained_payload_bytes": 134217728}`.

Place an edge proxy or CDN in front of the web service to replace [deploy/nginx.conf](../deploy/nginx.conf): terminate TLS, enforce per-IP rate limits on `/api/playtests/` (ingestion) and `/accounts/login/` (panel sign-in), cap ingestion request body size at `64k`, preserve `Referrer-Policy: no-referrer`, and omit query strings, `Referer`, and private routes from access logs. Verify that only the trusted proxy can set `X-Forwarded-Proto` (`DJANGO_SECURE_PROXY_SSL_HEADER`) and restrict `GUNICORN_FORWARDED_ALLOW_IPS` to the platform proxy boundary where supported.

### Onboard a cohort (`playtest_cohort` and `maintainer` role)

Use `manage.py playtest_cohort` to provision teams in one atomic transaction from a small `.json` or `.csv` file (game `title`, optional `studio` defaulting to `title`, and member `username`, `role` in `maintainer|reviewer|reader`, and optional `email`—omit `email` to store usernames only):

```json
{
  "teams": [
    {
      "title": "Signal Garden",
      "studio": "Team Alpha",
      "members": [
        {"username": "ana", "role": "maintainer"},
        {"username": "luis", "role": "reviewer"}
      ]
    }
  ]
}
```

CSV uses columns `title,studio,username,role,email` (`studio` and `email` are optional) with one member per row. Validate first with `--dry-run`, then apply and write one-time passwords to a new mode-`0600` file (never printed to stdout or logs):

```bash
python manage.py playtest_cohort --input cohort.json --dry-run
python manage.py playtest_cohort --input cohort.json --output /tmp/cohort-credentials.json
```

By default `playtest_cohort` refuses a game title or username that already exists, so a new team never gains access to another team's project because two cohorts chose the same name. Pass `--reuse-existing` for deliberate re-runs and role changes: it reuses existing games (by exact title), studios, and accounts without resetting existing passwords, creates missing accounts with random one-time passwords, and creates or updates `PlaytestMembership` rows. It never grants `is_staff`, `is_superuser`, or global permissions; on any validation or conflict error, the transaction rolls back and the output file is removed. Distribute each one-time password privately and delete the credentials file immediately after handoff.

Assign team leads the `maintainer` role and teammates `reviewer` or `reader`:

- **`maintainer`** can review their own project, create standard builds and rounds, open synthetic test rounds, and pause collection for that project.
- **Operator-only** actions remain restricted to active staff users with `playtests.manage_playtests`: opening or resuming human rounds, creating/archiving games, managing memberships, `/admin/`, `/playtests/operations/`, and telemetry purges.

### Player deletion requests

All player deletion requests go to the shared instance's `PLAYTESTS_OPERATOR_CONTACT`, not to individual teams. The operator verifies each request and executes the audited, restore-durable tester purge (`manage.py purge_playtest_telemetry --tester <TESTER_UUID> --reason player_request --operator <USERNAME> --apply`).

## Scheduled retention purge and management commands

Purge, reconcile and summary rebuild default to a dry-run. Purge and reconcile emit aggregate JSON; rebuild may report failed internal run IDs and a `next_after` cursor. Keep command output private.

### `playtest_maintenance`

`python manage.py playtest_maintenance --once` applies one bounded maintenance cycle (also the default); use `--loop` for a worker. Pass `--advisory-lock` when running embedded maintenance across multiple replicas so PostgreSQL session advisory lock (`pg_try_advisory_lock`) skips overlapping cycles (no-op on SQLite). It calls purge, rebuild and `retention_problems()` directly. Purge stops on complete, continues on progressing with a one-second pause, and warns/backs off two seconds on hard failures. Rebuild carries `next_after` across passes, stops on null or `complete=true`, and warns on errors or an exhausted scan. Failed summaries do not fail retention readiness. The final retention check runs even after purge/rebuild errors.

`--once` exits `1` on any hard purge failure or retention check failure and `0` otherwise, including a bounded progressing backlog that is still ready. `--loop` logs failures and waits until the next cycle; `SIGTERM`/`SIGINT` interrupt waits and stop after the current bounded operation. Existing purge/rebuild commands retain their dry-run defaults; this scheduler always applies changes.

| Option | Environment default | Bounds |
|---|---|---|
| `--purge-limit` | `PURGE_LIMIT=25` | 1–1000 runs/pass |
| `--purge-batch-size` | `PURGE_BATCH_SIZE=1` | 1–10 runs/group |
| `--purge-time-budget` | `PURGE_TIME_BUDGET=15` | >0–120 seconds/pass |
| `--purge-max-passes` | `PURGE_MAX_PASSES=20` | 1–1000 passes/cycle |
| `--summary-max-passes` | `SUMMARY_MAX_PASSES=20` | 1–1000 passes/cycle |
| `--limit` | `SUMMARY_LIMIT=100` | 1–1000 runs/summary pass |
| `--time-budget` | `SUMMARY_TIME_BUDGET=15` | >0–120 seconds/summary pass |
| `--interval-seconds` | `MAINTENANCE_INTERVAL_SECONDS=3600` | 1–86400 seconds between cycles |

### `purge_playtests`

Deletes runs whose `expires_at <= now` (only when their round's upload window has closed or been revoked), re-applies active `PlaytestErasure` ledger entries (deleting any restored or re-uploaded runs of erased testers even if unexpired), cascades sessions/events/comments/receipts, clears `PlaytestDecision.evidence_run`, removes orphan testers, releases retained budget counters (never daily counters), trims expired `PlaytestRateWindow`, `PlaytestErasure`, and 14-day-old `PlaytestTrafficHour` rows, and updates `MaintenanceHeartbeat(name="purge_playtests")`.

```bash
.venv/bin/python manage.py purge_playtests --dry-run
.venv/bin/python manage.py purge_playtests --apply --limit 25 --batch-size 1 --time-budget 15
```

- `--limit`: 1–1000 runs per invocation (default `25`).
- `--batch-size`: 1–10 runs per transaction (default `1`).
- `--time-budget`: > 0 up to 120 seconds before stopping new groups (default `15`).
- Exit codes for `--apply`: `0` when `complete=true`; `3` when `progressing=true` (backlog remains without hard errors—callers loop without alerting); `1` on hard failure, blocked runs, or a stalled pass. Dry-run exits `0`.
- **Early operator purge:** For fabricated telemetry, quota flooding before the 6-month expiry, or player deletion requests by `tester_id`, the audited `purge_playtest_telemetry` command (below) deletes a targeted round, run, or tester's telemetry early, releases retained quota under the project lock, preserves anonymized `PlaytestDecision` records, and logs operator audit metadata without player data (see [docs/threat-model.md](threat-model.md)).

#### Purge throughput and how to raise it

- **Default throughput:** `25` runs/pass (`PURGE_LIMIT=25`) × `20` passes/cycle (`PURGE_MAX_PASSES=20`) × `1` nominal cycle/hour (`MAINTENANCE_INTERVAL_SECONDS=3600`) = **up to 500 runs per cycle** (nominally 12,000 runs/day, excluding command runtime and retry delays).
- **Raising throughput for high-volume jams:** Increase `PURGE_LIMIT` (up to `1000`), `PURGE_TIME_BUDGET` (up to `120` s), `PURGE_MAX_PASSES`, or shorten `MAINTENANCE_INTERVAL_SECONDS` (for example `900` for every 15 minutes). Raising `PURGE_BATCH_SIZE` (up to `10`) amortizes transactions per project, though each group holds `PlaytestProject FOR UPDATE` longer during active ingestion—keep `--batch-size` at `1`–`5` while a project is actively collecting. Example: `PURGE_LIMIT=100`, `PURGE_BATCH_SIZE=5`, `PURGE_TIME_BUDGET=30`, `PURGE_MAX_PASSES=20` handles up to **2,000 runs per cycle** (nominally 48,000 runs/day, excluding command runtime and retry delays).
- **Progressing backlog semantics:** A pass is classified as **`progressing`** when `apply=True`, `complete=False`, zero hard failure codes occurred (excluding `time_budget_reached` when rows were still deleted), `blocked_runs == 0`, expired runs or orphan testers remain, and the pass deleted at least one run or orphan tester. Progressing passes advance `MaintenanceHeartbeat.last_success_at` and clear `last_failures` so `/readyz/` and `playtest_status --check` stay healthy while a transient jam backlog drains—until any expired run becomes overdue past `MAINTENANCE_MAX_AGE_MINUTES` (`playtest_retention_backlog`) or a pass fails/stalls (`playtest_purge_failed`).

### `playtest_status`

Read-only diagnostic snapshot (project/round counts, retention heartbeat/backlog/warnings/ages, stored row counts, PostgreSQL table bytes, 24-hour traffic histogram) in JSON or Prometheus text format.

```bash
.venv/bin/python manage.py playtest_status
.venv/bin/python manage.py playtest_status --check
.venv/bin/python manage.py playtest_status --check-only
.venv/bin/python manage.py playtest_status --format prometheus
```

`--check` prints the full snapshot and exits non-zero if `retention.problems` is non-empty, using the same `retention_problems()` function as `/readyz/` (stale heartbeat, failed/stalled purge, or expired runs older than `MAINTENANCE_MAX_AGE_MINUTES`). `--check-only` runs only that lightweight retention readiness check (skipping table-size, row-count, and 24-hour traffic queries), making it suitable for frequent container healthchecks and cron probes. With max age `0`, or collection disabled and no stored runs/testers, historical failure codes are diagnostic only on both surfaces. A fresh, non-overdue, progressing backlog exits `0` and surfaces `retention.warnings = ["playtest_retention_progressing"]`.

### `reconcile_playtest_budget`

Recalculates `PlaytestBudget.retained_events` and `retained_bytes` for one `PlaytestProject` UUID without deleting detail or changing daily counters. Run only after inspecting a dry-run and backing up.

```bash
.venv/bin/python manage.py reconcile_playtest_budget --project <PLAYTEST_PROJECT_UUID> --dry-run
.venv/bin/python manage.py reconcile_playtest_budget --project <PLAYTEST_PROJECT_UUID> --apply
```

### `purge_playtest_telemetry`

Handle player requests through a private contact. Accept the tester ID from the game or a local export. Do not request the full file. Verify the request before applying a purge. The ID locates records and does not authenticate the requester. Review the dry run and investigate unexpected counts or projects before proceeding.

Deletes one round's, run's or tester's telemetry before its 6-month expiry: fabricated data, quota flooding, a player's deletion request (by the `tester_id` in their local export) or operator error. It cascades exactly like `purge_playtests`, releases retained quota under the project lock, sets `PlaytestDecision.evidence_run` to `NULL`, removes orphan testers, and leaves the scheduled-purge heartbeat untouched. Each project touched gets a `PlaytestOperatorPurge` audit row (operator, reason, scope, project/round, counts); the audit stores no tester or player IDs. Any `--tester` purge also writes a hash-only `PlaytestErasure` ledger entry (`sha256(round_id || ":" || tester_uuid)`, retained for at least the 6-month telemetry window) in the same transaction so scheduled purge and backup restores do not resurrect deleted tester data.

```bash
.venv/bin/python manage.py purge_playtest_telemetry --tester <TESTER_UUID> --reason player_request
.venv/bin/python manage.py purge_playtest_telemetry --tester <TESTER_UUID> --reason player_request \
  --operator <USERNAME> --apply
```

- Exactly one scope: `--round <ROUND_UUID>`, `--run <RUN_NUMBER>` or `--tester <TESTER_UUID>`.
- `--reason` is one of `fabricated_data`, `quota_flooding`, `player_request`, `operator_error`. `player_request` requires `--tester`; run/round scopes are refused with a message pointing to `--tester`. Other reasons may use any scope; run/round purges are not restore-durable and must be repeated after restoring an earlier backup.
- Dry-run is the default and reports `selected_runs`, `would_delete_runs`, `would_release_bytes` and `rounds_still_collecting`. `--apply` requires `--operator`, an active staff user with `playtests.manage_playtests`; `--batch-size` (1–100, default 10) sets runs per transaction.
- `--round` is refused (`round_still_collecting`) until the round's upload window has closed or been revoked, because clients may still re-send queued batches. `--run` and `--tester` are allowed on open rounds. Tester erasures block queued/new uploads with `410 tester_erased`; the project lock and a refreshed tester-run selection cover batches already in flight. A run-only purge has no ledger and may be re-uploaded; close/revoke its round if necessary.
- Each deletion group commits run deletion, retained budget release, any tester erasure ledger write, and the `PlaytestOperatorPurge` counter increment atomically. On failure the failing group rolls back completely, the command prints the partial JSON for earlier committed groups, exits non-zero with `playtest_operator_purge_refused: <code>`, and logs `playtest_operator_purge_failed type=<ExceptionType>`. Earlier committed groups stay deleted and accurately counted in the audit row (`completed_at` stays null until a full run finishes); rerun the same command to finish.

### `playtest_erasures`

Matching uses the indexed `(round, erasure_hash)` digest backfilled on `PlaytestTester` by migration `0008`, not a Python scan of unrelated testers. Scheduled purge selects with a cursor and SQL limit and reports remaining runs via SQL count. Restore application also traverses cursor-limited batches without materializing the run backlog.

Exports or re-applies the hash-only `PlaytestErasure` ledger so tester-scoped deletions survive restoring an older backup. Exported files hold only `round_id`, `sha256(round_id || ":" || tester_uuid)`, `reason`, `created_at`, and `expires_at`—never raw tester UUIDs.

```bash
# Export active erasure hashes before restoring an older backup
.venv/bin/python manage.py playtest_erasures export --output erasures.json

# After restoring and running migrations, preview and re-apply erasures
.venv/bin/python manage.py playtest_erasures apply --input erasures.json --dry-run
.venv/bin/python manage.py playtest_erasures apply --input erasures.json
```

### `rebuild_playtest_summaries`

Compose maintenance and the documented host cron run bounded cursor passes hourly, carrying `next_after` between passes and stopping when `next_after` is `null` (so permanently failing runs cannot starve later runs). `playtest_status` reports pending and failed summary counts as warnings; Prometheus exposes summary rebuild gauges. Pending or failed summaries do not fail `/readyz/` or `playtest_status --check`.

Recomputes stale (or `--force` all) unexpired `PlaytestRun.summary` JSON payloads in bounded batches without opening collection.

```bash
.venv/bin/python manage.py rebuild_playtest_summaries --dry-run
.venv/bin/python manage.py rebuild_playtest_summaries --apply --limit 100 --time-budget 15 --after 0
```

Pass `--after <next_after>` from the previous JSON output between batches and stop when `next_after` is `null`.

The JSON reports `selected`, `rebuilt`, `changed`, `failed` (internal run IDs), `marked_failed`, `remaining`, `pending_total`, `failed_total`, `next_after` and `complete`. A run whose replay raises a non-database error is marked with `rebuild_failed_at` and a `rebuild_error` code, logged as `playtest_summary_rebuild_failed type=<ExceptionType>`, and skipped by later scheduled passes; database errors are treated as transient and stay eligible. Replay runs without holding locks; the result is stored under the project lock only if the run did not change meanwhile. After fixing the cause, run `rebuild_playtest_summaries --apply --retry-failed --after 0` and carry `next_after`; a successful rebuild clears the mark. `playtest_status` reports the counts as `summaries_pending_rebuild` and `summaries_failed_rebuild`.

## Health, readiness, observability, and alerting

- `GET /healthz/` — Liveness probe (`200 {"status": "ok"}`, `Cache-Control: no-store`). No database query. Handled directly by `apps.core.middleware.HealthCheckMiddleware` before `Host` validation or HTTPS redirects, so PaaS/load-balancer health probes (such as `healthcheck.railway.app` or internal IPs) succeed without adding probe hostnames to `ALLOWED_HOSTS`.
- `GET /readyz/` — Readiness probe (`200 {"status": "ok", "problems": []}` or `503 {"status": "degraded", "problems": [...]}`). Runs `SELECT 1` and, if the database is reachable, calls `retention_problems()`:
  - `database_unavailable` — database connection or query failed.
  - `playtest_purge_stale` — no `purge_playtests` heartbeat or `last_run_at` / `last_success_at` older than `MAINTENANCE_MAX_AGE_MINUTES`.
  - `playtest_purge_failed` — the latest heartbeat recorded a hard failure (`accounting_mismatch`, `purge_batch_failed`, `orphan_cleanup_failed`, `blocked_runs`, `time_budget_reached` with zero progress, or `retention_stalled`).
  - `playtest_retention_backlog` — runs exist with `expires_at <= now - MAINTENANCE_MAX_AGE_MINUTES` (overdue past the configured readiness window).
  - Non-overdue, actively draining backlogs do **not** fail `/readyz/`; instead they surface as `retention.warnings = ["playtest_retention_progressing"]` in `playtest_status` and `/playtests/operations/`.
- **Automatic upload pause on retention failure:** Batch ingestion (`POST /api/playtests/v1/batches/`) shares `retention_problems()` with `/readyz/` and `playtest_status --check` (through a 5-second per-process cache that `purge_playtests --apply` clears immediately in-process). Whenever retention maintenance is missing, stale, failing, or has an overdue backlog while `PLAYTESTS_COLLECTION_ENABLED=true`, the receiver rejects new batches with `503 {"error": "collection_paused"}` and `Retry-After: 120` before touching rate limits or writing runs, so clients retry with backoff instead of aborting. Fresh installations with `PLAYTESTS_COLLECTION_ENABLED=false` and no stored runs or testers are not blocked. The round connection page also shows an operator alert while uploads are paused by retention. Once the `maintenance` service (or a manual `manage.py playtest_maintenance --once` / `manage.py purge_playtests --apply` pass) succeeds and clears the problem, uploads resume automatically within 5 seconds without restarting web workers.
- `GET /playtests/operations/` — Authenticated operator-only JSON endpoint returning the same aggregate snapshot as `playtest_status`.
- `manage.py playtest_status --format prometheus` — Aggregate-only Prometheus text exposition (counts and sizes, no tester or run identifiers) format 0.0.4 (`playtest_retention_*`, `playtest_stored_*`, `playtest_traffic_24h_*`, `playtest_postgres_relations_bytes`) for `node_exporter` textfile collector or Pushgateway without exposing an unauthenticated HTTP metrics surface.

Both `/healthz/` and `/readyz/` are exempt from `SECURE_SSL_REDIRECT` so local container and load-balancer HTTP probes succeed.

### Exporting metrics to Prometheus (`node_exporter` textfile collector)

Run every 5 minutes via cron (atomic write via temporary file):

```cron
*/5 * * * * cd /srv/playtest-lab && .venv/bin/python manage.py playtest_status --format prometheus > /var/lib/node_exporter/textfile_collector/playtest_lab.prom.$$ && mv /var/lib/node_exporter/textfile_collector/playtest_lab.prom.$$ /var/lib/node_exporter/textfile_collector/playtest_lab.prom
```

External JSON monitors can also poll `manage.py playtest_status` (or operator-authenticated `GET /playtests/operations/`) and read `retention.problems`, `retention.warnings`, `retention.heartbeat_age_seconds`, `retention.last_success_age_seconds`, `retention.oldest_expired_age_seconds`, `stored.postgres_relations_bytes`, and `traffic_last_24_hours.*`.

### Recommended alerts

| Signal | Condition | Severity | Operator action |
|---|---|---|---|
| Readiness degraded | `/readyz/` returns `503` or `playtest_retention_ready == 0` for 10 min | High | Inspect `/readyz/` `problems` and `playtest_status` JSON; check DB connectivity or maintenance worker. |
| Purge heartbeat stale | `playtest_retention_heartbeat_present == 0` (when collection/data active) or `playtest_retention_last_success_age_seconds > 7200` | High | Check `maintenance` container / host cron logs and run `purge_playtests --apply`. |
| Overdue retention backlog | `playtest_retention_oldest_expired_age_seconds > 43200` (12 h, warning) or `playtest_retention_backlog` in `problems` (25 h, critical) | Medium / High | Raise `PURGE_LIMIT` / `PURGE_MAX_PASSES` or run manual bounded passes before the 25 h readiness ceiling. |
| Sustained progressing backlog | `playtest_retention_warnings_total > 0` for > 6 hours | Medium | Review purge throughput (`500` runs/cycle default) and increase `PURGE_LIMIT` / `PURGE_BATCH_SIZE` if a jam wave expired. |
| Ingestion server errors | `playtest_traffic_24h_server_errors > 0` (or delta > 0 over 5 min) | High | Inspect sanitized Gunicorn error logs and PostgreSQL lock/disk health. |
| Elevated throttling | `playtest_traffic_24h_throttled / playtest_traffic_24h_requests > 0.1` (with `requests > 50`) | Medium | Check for quota flooding or misconfigured client retry loops; inspect paused/revoked rounds and Nginx `limit_req`. |
| Summary rebuild pending | `playtest_summaries_pending_rebuild > 0` | Warning | Check maintenance rebuild logs; repeated failures require a manual bounded rebuild. Readiness stays healthy. |
| Summary rebuild failed | `playtest_summaries_failed_rebuild > 0` | Warning | Check `playtest_summary_rebuild_failed` log lines for the exception type, fix the cause, then run `rebuild_playtest_summaries --apply --retry-failed`. Readiness stays healthy. |
| Latency degradation | `playtest_traffic_24h_p95_bucket_upper_ms >= 1000` | Medium | Check PostgreSQL CPU/locks, `rebuild_playtest_summaries` contention, or large gap-fill replays. |
| Database growth | `playtest_postgres_relations_bytes` approaching disk threshold | Medium | Verify retention purge is draining, tighten `PLAYTESTS_INGESTION_LIMITS` retained caps, or expand storage. |

## Backups and restore

Backups must stay encrypted, private, and aligned with the 6-month retention window. Restoring an older backup can resurrect runs that expired or were erased since the dump was taken; **always export the erasure ledger first (`playtest_erasures export`), restore into a quarantined environment with `PLAYTESTS_COLLECTION_ENABLED=false`, re-apply erasures (`playtest_erasures apply`), and purge expired runs before reopening traffic.**

See [deploy/README.md](../deploy/README.md#3-postgresql-backup-and-restore) for the exact `pg_dump`, `pg_restore`, migration, and quarantine purge commands.

## Upgrades

1. Pause traffic or verify that the target release preserves wire compatibility with all active rounds (see [docs/versioning.md](versioning.md)).
2. Take a PostgreSQL backup ([deploy/README.md](../deploy/README.md#backup-pg_dump)).
3. Pull the new code and rebuild (`docker compose build` or `uv sync --frozen --no-dev`).
4. Run `manage.py check --deploy --fail-level WARNING` and `manage.py migrate --noinput`.
5. Rebuild static files (`manage.py collectstatic --noinput`; automatic in Docker image builds).
6. If any adapter bumped `SUMMARY_VERSION`, run `manage.py rebuild_playtest_summaries --apply --after <next_after>` in bounded batches, starting at `--after 0` and carrying `next_after` until it is `null`.
7. Confirm `/readyz/` returns `200 OK` and `manage.py playtest_status --check` succeeds.

### Dependency and base-image updates

Dependency, GitHub Actions, and Docker base-image updates are performed manually on demand (automated Dependabot pull requests are disabled). When updating dependencies, refresh `uv.lock` (`uv lock --upgrade`), pin new base-image digests in `Dockerfile`, and run the full verification suite including `pip-audit` (see [CONTRIBUTING.md](../CONTRIBUTING.md#4-lint-formatting-type-checking-and-dependency-audit)).

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Startup fails with `ImproperlyConfigured: DJANGO_SECRET_KEY ...` | `DJANGO_DEBUG` is `false` and key is missing, short, or uses a placeholder (`dev-*`, `change-me`, `replace-with`, `insecure`). | Generate a 48+ char random secret and set `DJANGO_SECRET_KEY` in the runtime environment. |
| `/readyz/` returns `503` with `playtest_purge_stale` | Collection is enabled **or** stored runs/testers exist, and `purge_playtests --apply` has not completed within `MAINTENANCE_MAX_AGE_MINUTES` (default `1500`). | Check the `maintenance` container logs or host cron, then run `manage.py purge_playtests --apply` until `complete=true`. |
| WSGI startup or `manage.py check` fails with `playtests.E001` | An entry in `PLAYTESTS_ALLOWED_ORIGINS` is not an exact `https://host[:port]` origin (for example, trailing slash, path, `http://`, or wildcard). | Fix `PLAYTESTS_ALLOWED_ORIGINS` to contain only exact HTTPS origins such as `https://html-classic.itch.zone`. |
| WSGI startup or `manage.py check` fails with `playtests.E010` | Invalid server policy or project overrides: unknown key, non-integer/non-positive value, wire ceiling increased, safety maximum exceeded or invalid cross-limit relationship. | Correct bounds using [policy](ingestion.md#operator-policy); run `manage.py check --database default` to validate saved project overrides as well. |
| WSGI startup or `manage.py check` fails with `playtests.E011` | A built-in or `PLAYTESTS_ADAPTER_REGISTRIES` entry has an unsupported `api_version` / `envelope_version`, duplicate adapter ID, unimportable module or missing `AdapterModule` attribute, empty `rulesets`, missing or invalid Draft 2020-12 schema, missing fixture manifest, or broken template library / template path. | Fix the registry entry, adapter module, schema, fixtures, or template references until `manage.py check` reports zero `playtests.E011` errors. |
| `purge_playtests` reports `accounting_mismatch` | `PlaytestBudget` retained counters drifted below the runs being purged. | Run `manage.py reconcile_playtest_budget --project <uuid> --dry-run`, inspect, back up, then `--apply`, and re-run `purge_playtests --apply`. |
| `purge_playtests` reports `blocked_runs > 0` | A run expired while its round's upload window has not ended or been revoked. | Inspect the round dates in `/admin/` and close or revoke the round before retrying purge. |
| Ingestion returns `503 collection_paused` | `PLAYTESTS_COLLECTION_ENABLED=false`, project disabled/archived, round is draft/paused, current time is before `opened_at`, or retention maintenance is missing/stale/failing/overdue (`retention_problems()` non-empty). | Enable the global flag, enable the project, open the round, and uncheck `collection_paused`. If the round connection page shows the retention maintenance alert (or `/readyz/` returns `503`), run `manage.py playtest_status --check`, fix the `maintenance` service or cron, and run `manage.py playtest_maintenance --once`; uploads resume automatically within 5 seconds after recovery. |
| Ingestion returns `403 origin_denied` | Request `Origin` is missing from `PLAYTESTS_ALLOWED_ORIGINS` or does not exactly match `PlaytestRound.browser_origin` (must be `https://host[:port]` with no path or trailing slash). | Add the exact origin to `PLAYTESTS_ALLOWED_ORIGINS` (and `$playtest_cors_origin` in `deploy/nginx.conf`) and create/configure a round with that exact `browser_origin`. |
| Ingestion returns `404 collection_unavailable` | Unknown `collection_id`, or `build_id` / `round_id` / `adapter` in the payload does not match the configured round. | A ruleset mismatch instead returns `422 unsupported_version`. Verify the client's embedded UUIDs and adapter against the round configuration in `/playtests/projects/<id>/rounds/<id>/`. |
| Review page warns that runs need their summary rebuilt | Stored `run.summary_version` differs from the adapter's current `SUMMARY_VERSION` (GET requests never replay events on the fly). | Run `manage.py rebuild_playtest_summaries --apply --after <next_after>` from `--after 0` until `next_after` is `null` (inspect any permanently failed runs reported by `playtest_status`). |
