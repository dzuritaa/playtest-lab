# Deployment & Operations Notes

For optional [self-service Cloud registration](../docs/cloud.md) and [external player invitations](../docs/invitations.md), use the source checkout with migration 0013. Keep the `builds` volume private and include it in any backup that needs to restore hosted downloads. The bundled Nginx rules exclude signup and invitation paths from access logs and apply larger request sizes only to the dedicated cover and ZIP forms.

## Quickstart de producción (6 variables)

### Opción A: VPS con Docker Compose + Caddy auto-TLS (`--profile tls`)

Apunta los registros DNS A/AAAA de tu dominio al servidor, crea `.env` desde `.env.example` con las **6 variables esenciales**:

```dotenv
DJANGO_SECRET_KEY=<python -c "import secrets; print(secrets.token_urlsafe(48))">
POSTGRES_PASSWORD=<clave-aleatoria-fuerte>
PUBLIC_BASE_URL=https://playtests.example.com
PUBLIC_DOMAIN=playtests.example.com
PLAYTESTS_OPERATOR_NAME=Tu Estudio
PLAYTESTS_OPERATOR_CONTACT=mailto:privacidad@example.com
```

Inicia base de datos, migraciones, web, mantenimiento y TLS automático (Let's Encrypt en puertos 80/443):

```sh
docker compose --profile tls up -d --build
docker compose exec web python manage.py createsuperuser
```

`PUBLIC_BASE_URL` deriva automáticamente `DJANGO_ALLOWED_HOSTS` y `DJANGO_CSRF_TRUSTED_ORIGINS`.

### Opción B: PaaS en un solo contenedor (Railway / Render / Fly.io)

Usa los manifiestos incluidos ([railway.toml](../railway.toml) o [render.yaml](../render.yaml)) y un PostgreSQL administrado. El `CMD` del `Dockerfile` (`config/entrypoint.sh`) soporta modo single-container opt-in con estas 6 variables mínimas:

```dotenv
DJANGO_SECRET_KEY=<clave-aleatoria-de-48+-caracteres>
DATABASE_URL=postgres://...
PUBLIC_BASE_URL=https://playtests.example.com
PLAYTESTS_OPERATOR_CONTACT=mailto:privacidad@example.com
PLAYTESTS_AUTO_MIGRATE=true
PLAYTESTS_EMBEDDED_MAINTENANCE=true
```

- `PLAYTESTS_AUTO_MIGRATE=true` ejecuta `python manage.py migrate --noinput` antes de iniciar Gunicorn.
- `PLAYTESTS_EMBEDDED_MAINTENANCE=true` lanza `playtest_maintenance --loop --advisory-lock` en paralelo y lo detiene limpiamente en `SIGTERM`. El advisory lock de PostgreSQL evita ciclos duplicados si escalas varias réplicas web.
- `/healthz/` responde `200 {"status": "ok"}` antes de validar `Host` o redirigir a HTTPS (`HealthCheckMiddleware`), por lo que las sondas de Railway, Render y balanceadores por IP nunca fallan con `400 DisallowedHost` ni `301`.
- Mantén `PLAYTESTS_COLLECTION_ENABLED=false` hasta verificar TLS, límites perimetrales y `/readyz/`.

### Nota para poolers de PostgreSQL (PgBouncer / Neon / Supabase)

Los poolers en modo transacción (PgBouncer, Neon pooled URL, Supabase Supavisor) rechazan parámetros de inicio `options=-c lock_timeout=...` y requieren cerrar conexiones persistentes de Django. Define:

```dotenv
DJANGO_CONN_MAX_AGE=0
DJANGO_DB_LOCK_TIMEOUT_MS=0
DJANGO_DB_STATEMENT_TIMEOUT_MS=0
```

### Almacenamiento privado de builds (`PLAYTESTS_BUILD_ROOT` y `PLAYTESTS_X_ACCEL_REDIRECT`)

- **`PLAYTESTS_BUILD_ROOT`**: directorio privado fuera del web root para archivos `.zip` de builds jugables (en Docker Compose se monta el volumen `builds` en `/app/private-builds`). En Docker el contenedor corre como UID `10001` (`app`); si montas un volumen del host o PaaS, asegúrate de que sea escribible por UID `10001` (`chown 10001:10001`). `python manage.py check --deploy` verifica permisos y reporta `playtests.W004` si el directorio falta o no es escribible.
- **`PLAYTESTS_X_ACCEL_REDIRECT`**: prefijo interno opcional de Nginx (por ejemplo `/_internal/builds`, ver bloque comentado en [nginx.conf](nginx.conf)) para delegar descargas autorizadas desde Django a Nginx sin ocupar workers de Gunicorn. Vacío por defecto (Django sirve el archivo directamente).

## Versioned prebuilt image

After a tagged distribution workflow has published a server image, set `PLAYTEST_LAB_IMAGE=ghcr.io/dzuritaa/playtest-lab`, `PLAYTEST_LAB_IMAGE_TAG` to that published tag, and `PLAYTEST_LAB_PULL_POLICY=missing` in `.env`. Keep the required server secrets and production HTTPS settings from the existing setup instructions. Then run:

```sh
docker compose pull --policy always
docker compose up -d --no-build
docker compose exec web python manage.py createsuperuser
```

The final command is a one-time interactive administrator setup inside the container; the host does not need Python. For automated or headless provisioning, pass Django's standard non-interactive variables:

```sh
docker compose exec -T \
  -e DJANGO_SUPERUSER_USERNAME=admin \
  -e DJANGO_SUPERUSER_EMAIL=admin@example.com \
  -e DJANGO_SUPERUSER_PASSWORD='replace-with-strong-password' \
  web python manage.py createsuperuser --noinput
```

The shared image also runs migrations and scheduled maintenance. A source checkout can continue using the default image name and `docker compose up -d --build`. No registry image is published merely by editing this repository; the tagged distribution workflow must complete first.

## Zero-config HTTPS with Caddy (optional profile)

For a single VPS without an existing host Nginx server, enable the bundled `tls` Compose profile (powered by [Caddyfile](Caddyfile)). Point your domain's DNS A/AAAA records to the server, set `PUBLIC_DOMAIN=playtests.example.com` and `PUBLIC_BASE_URL=https://playtests.example.com` in `.env`, and start the stack with:

```sh
docker compose --profile tls up -d
```

Caddy terminates TLS automatically via Let's Encrypt on ports 80/443 and forwards requests to `web:8000` over the internal Compose network (`GUNICORN_FORWARDED_ALLOW_IPS` already includes `172.16.0.0/12`). Omit `--profile tls` if you terminate TLS in host Nginx or a cloud load balancer.

Once signed in, use **Create a game** in the panel and follow [the standard Unity playtest guide](../docs/standard-telemetry.md).

## 1. Reverse Proxy as the Abuse-Protection Front Door

Docker Compose publishes Gunicorn on host `127.0.0.1:8000` by default. The process itself defaults to `0.0.0.0:8000` inside its container; for bare-metal hosting set `GUNICORN_BIND=127.0.0.1:8000`. Place a reverse proxy (see [nginx.conf](nginx.conf)) in front of it.

Why the proxy is required in production:

- **Per-client-IP rate limiting before Django/PostgreSQL:** The application's global rate limiter (`1200/min` shared plus `6/min` reserved per active project, bounding total worst-case admission to `<= 1200 + 6×P/min`) is a last-resort database circuit breaker, not edge abuse protection. The Nginx sample enforces `2 req/s` (`burst=16`, at most `120/min` sustained per IP—10× below the global breaker) on `POST /api/playtests/v1/batches/` and `5 req/m` on login routes before requests reach Gunicorn or SQL.
- **64 KB body cap, timeouts, and proxy-error CORS (`413` batch-split recovery):** `client_max_body_size 64k` and `client_body_timeout 10s` on `/api/playtests/v1/batches/` reject oversized or slow uploads before tying up sync Gunicorn workers. Keep the `$playtest_cors_origin` map in `deploy/nginx.conf` synchronized with `PLAYTESTS_ALLOWED_ORIGINS` (exact `https://host[:port]` entries only; never `*`). Nginx sends those exact-origin CORS headers (`Access-Control-Allow-Origin`, `Access-Control-Expose-Headers: Retry-After`, `Vary: Origin`) on Nginx-generated `413`, `429`, `502`, `503`, and `504` responses via dedicated `@playtest_ingest_*` locations while leaving proxied Django responses untouched (`proxy_intercept_errors off`). Because browser clients can read `413 {"error":"payload_too_large"}`, they recover by splitting the batch into smaller event chunks (for example halving the batch) and retrying instead of endlessly re-sending the oversized payload; if a single event still exceeds the limit, the client should drop or quarantine that event so the queue does not stall.
- **Strict Content-Security-Policy:** Both Django (`apps.core.middleware.ContentSecurityPolicyMiddleware`) and `deploy/nginx.conf` send `Content-Security-Policy: default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'` so no inline scripts or third-party assets can run.
- **TLS termination and trusted proxy headers:** Nginx terminates TLS 1.2/1.3 and overwrites `X-Forwarded-Proto` with `$scheme`. Two separate settings govern forwarded headers:
  - **`DJANGO_SECURE_PROXY_SSL_HEADER=HTTP_X_FORWARDED_PROTO,https` (Django):** Django reads `HTTP_X_FORWARDED_PROTO` directly from the WSGI environment; Gunicorn's `GUNICORN_FORWARDED_ALLOW_IPS` does **not** shield it from header spoofing. The real safeguard is network isolation (`BIND_ADDRESS=127.0.0.1` so untrusted clients cannot bypass Nginx) plus Nginx overwriting `X-Forwarded-Proto`. Set `DJANGO_SECURE_PROXY_SSL_HEADER=` (empty) whenever Gunicorn is reachable without a trusted TLS reverse proxy.
  - **`GUNICORN_FORWARDED_ALLOW_IPS` (Gunicorn):** Controls which peer IPs Gunicorn trusts for its own `wsgi.url_scheme` and `REMOTE_ADDR` handling. Use `127.0.0.1` when host Nginx talks directly to host Gunicorn. When host Nginx proxies to the Docker Compose `web` container on `127.0.0.1:8000`, Docker bridge NAT rewrites the peer IP seen inside the container to the **Docker bridge gateway** (for example `172.17.0.1` or the Compose network gateway `172.x.0.1`), not `127.0.0.1`; set `GUNICORN_FORWARDED_ALLOW_IPS` to that bridge gateway IP/CIDR (or `172.16.0.0/12` on a host-loopback-bound stack) while keeping `BIND_ADDRESS=127.0.0.1`.
- **Privacy-safe logging:** Private pages and the proxy both send `Referrer-Policy: no-referrer` so browsers never attach private URLs or `?tester=` UUIDs to static or follow-up requests. `deploy/nginx.conf` defines `log_format playtest_safe` (omitting query strings and `$http_referer`), suppresses access logs on `/playtests/`, `/api/playtests/`, `/admin/playtests/`, and health probes via `map $uri $playtest_loggable` and `access_log off`, sets `log_not_found off`, and sets server-level `error_log` to `crit` (because Nginx appends raw client `Referer` headers to `error`-level entries on upstream or file errors; Django and Gunicorn emit sanitized HTTP error logs via `PlaytestPrivacyFilter`).

## 2. Scheduled Retention Purge (6-Month Expiry)

`MAINTENANCE_MAX_AGE_MINUTES` defaults to `1500` (25 hours) regardless of `PLAYTESTS_COLLECTION_ENABLED`. Whenever collection is enabled **or** stored runs/testers exist, `/readyz/` returns `503 degraded` until a successful `purge_playtests --apply` heartbeat exists and stays fresh (empty instances with collection disabled return `200 ok`).

- **Docker Compose:** The `maintenance` service runs `python manage.py playtest_maintenance --loop`: bounded purge passes, cursor-based summary rebuilds, and the shared retention readiness check, repeated hourly. Progressing purge passes continue without warnings; real failures warn and back off. Summary failures warn without failing retention readiness. `SIGTERM`/`SIGINT` stop after the current bounded operation, interrupting waits.
- **Non-Docker hosts (cron):** Run the same cycle hourly. `--once` (the default) exits non-zero on a hard purge failure or failed retention readiness check:

```cron
15 * * * * cd /srv/playtest-lab && .venv/bin/python manage.py playtest_maintenance --once
```

Defaults: 25 runs/purge pass × 20 passes/cycle (up to 500 runs), batch size 1, 15 seconds/pass; summaries use 100 runs/pass, 15 seconds/pass and at most 20 passes, carrying `next_after` until null or `complete=true`. Configure `PURGE_LIMIT`, `PURGE_BATCH_SIZE`, `PURGE_TIME_BUDGET`, `PURGE_MAX_PASSES`, `SUMMARY_LIMIT`, `SUMMARY_TIME_BUDGET`, `SUMMARY_MAX_PASSES`, and `MAINTENANCE_INTERVAL_SECONDS`, or use the command's bounded CLI options (see [operations](../docs/operations.md#playtest_maintenance)). The container healthcheck uses `playtest_status --check-only` so periodic Docker probes stay lightweight.

## 3. PostgreSQL Backup and Restore

Keep backups encrypted, private, and on a retention schedule no longer than the 6-month privacy promise you disclose to players (or purge immediately on restore as below).

### Backup (`pg_dump`)

```bash
# Host PostgreSQL
pg_dump --format=custom --no-owner --no-acl "$DATABASE_URL" > "playtest-lab-$(date -u +%Y%m%dT%H%M%SZ).dump"

# Docker Compose
docker compose exec -T db pg_dump --format=custom --no-owner --no-acl -U "${POSTGRES_USER:-playtest}" "${POSTGRES_DB:-playtest_lab}" > "playtest-lab-$(date -u +%Y%m%dT%H%M%SZ).dump"
```

### Restore Into Quarantine, Re-Apply Erasures, and Purge Before Reopening

Older backups can contain runs that have already passed their 6-month `expires_at` deadline or belong to testers who requested deletion after the backup was taken. Never restore a backup directly onto a publicly reachable instance with collection enabled.

1. **Export the erasure ledger before restoring** (from the current database or newest backup; the file holds SHA-256 hashes only, never raw tester UUIDs):
   ```bash
   python manage.py playtest_erasures export --output erasures.json
   ```
2. **Quarantine the target environment:** Stop external traffic (block the proxy upstream) and keep `PLAYTESTS_COLLECTION_ENABLED=false`.
3. **Restore into a fresh database:**
   ```bash
   createdb playtest_lab_restore
   pg_restore --no-owner --no-acl --exit-on-error --dbname=playtest_lab_restore playtest-lab-TIMESTAMP.dump
   ```
4. **Point `DATABASE_URL` at the quarantined restored database and run migrations:**
   ```bash
   export DATABASE_URL="postgres://USER:PASSWORD@HOST:5432/playtest_lab_restore"
   python manage.py migrate --noinput
   ```
5. **Re-apply the erasure ledger** so tester-scoped deletions recorded since the backup date are not resurrected:
   ```bash
   python manage.py playtest_erasures apply --input erasures.json --dry-run
   python manage.py playtest_erasures apply --input erasures.json
   ```
6. **Physically purge every run that expired since the backup was taken** using a bounded loop (exits `0` when complete, continues on `3` while progressing, and aborts immediately on `1`—for example `accounting_mismatch` or `blocked_runs`; run `reconcile_playtest_budget` before retrying if `accounting_mismatch` occurs):
   ```bash
   python manage.py purge_playtests --dry-run
   p=0
   while [ "$p" -lt 50 ]; do
     p=$((p + 1))
     rc=0
     python manage.py purge_playtests --apply || rc=$?
     if [ "$rc" -eq 0 ]; then
       break
     elif [ "$rc" -eq 3 ]; then
       sleep 2
       continue
     fi
     echo "Purge stopped with exit=$rc on pass $p (inspect output; run reconcile_playtest_budget on accounting_mismatch)." >&2
     exit 1
   done
   python manage.py playtest_status --check
   ```
7. **Switch web and maintenance to the validated restored `DATABASE_URL`, then reopen only after `playtest_status --check` succeeds and `/readyz/` returns `200 OK`:** Re-enable `PLAYTESTS_COLLECTION_ENABLED=true` (if applicable) and restore reverse-proxy traffic.

Run/round operator purges for reasons other than `player_request` are not restore-durable: repeat them explicitly against the quarantined database if required. Player deletion requests require tester scope and the latest separately exported ledger. Migration `playtests.0008` backfills indexed round-scoped tester digests before erasure application, preserving existing evidence. Reapplication processes SQL-limited cursor batches and counts remaining matches in SQL; subsequent live uploads for erased testers receive terminal `410 tester_erased`.

Before restarting after policy changes, run `python manage.py check --database default`: server rates/budgets may be raised within safety bounds and per-project overrides can be edited in operator admin, while global rate must exceed every project rate. See [policy](../docs/ingestion.md#operator-policy). `/readyz/` and `playtest_status --check` share retention logic, including disabled checks (`MAINTENANCE_MAX_AGE_MINUTES=0`) and an empty instance with collection disabled.
