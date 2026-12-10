# Deployment & Operations Notes

## 1. Reverse Proxy as the Abuse-Protection Front Door

Docker Compose publishes Gunicorn on host `127.0.0.1:8000` by default. The process itself defaults to `0.0.0.0:8000` inside its container; for bare-metal hosting set `GUNICORN_BIND=127.0.0.1:8000`. Place a reverse proxy (see [nginx.conf](nginx.conf)) in front of it.

Why the proxy is required in production:

- **Per-client-IP rate limiting before Django/PostgreSQL:** The application's global rate limiter (`1200/min`) is a last-resort database circuit breaker, not edge abuse protection. The Nginx sample enforces `2 req/s` (`burst=16`, at most `120/min` sustained per IP—10× below the global breaker) on `POST /api/playtests/v1/batches/` and `5 req/m` on login routes before requests reach Gunicorn or SQL.
- **64 KB body cap, timeouts, and proxy-error CORS (`413` batch-split recovery):** `client_max_body_size 64k` and `client_body_timeout 10s` on `/api/playtests/v1/batches/` reject oversized or slow uploads before tying up sync Gunicorn workers. Keep the `$playtest_cors_origin` map in `deploy/nginx.conf` synchronized with `PLAYTESTS_ALLOWED_ORIGINS` (exact `https://host[:port]` entries only; never `*`). Nginx sends those exact-origin CORS headers (`Access-Control-Allow-Origin`, `Access-Control-Expose-Headers: Retry-After`, `Vary: Origin`) on Nginx-generated `413`, `429`, `502`, `503`, and `504` responses via dedicated `@playtest_ingest_*` locations while leaving proxied Django responses untouched (`proxy_intercept_errors off`). Because browser clients can read `413 {"error":"payload_too_large"}`, they recover by splitting the batch into smaller event chunks (for example halving the batch) and retrying instead of endlessly re-sending the oversized payload; if a single event still exceeds the limit, the client should drop or quarantine that event so the queue does not stall.
- **Strict Content-Security-Policy:** Both Django (`apps.core.middleware.ContentSecurityPolicyMiddleware`) and `deploy/nginx.conf` send `Content-Security-Policy: default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'` so no inline scripts or third-party assets can run.
- **TLS termination and trusted proxy headers:** Nginx terminates TLS 1.2/1.3 and overwrites `X-Forwarded-Proto` with `$scheme`. Two separate settings govern forwarded headers:
  - **`DJANGO_SECURE_PROXY_SSL_HEADER=HTTP_X_FORWARDED_PROTO,https` (Django):** Django reads `HTTP_X_FORWARDED_PROTO` directly from the WSGI environment; Gunicorn's `GUNICORN_FORWARDED_ALLOW_IPS` does **not** shield it from header spoofing. The real safeguard is network isolation (`BIND_ADDRESS=127.0.0.1` so untrusted clients cannot bypass Nginx) plus Nginx overwriting `X-Forwarded-Proto`. Set `DJANGO_SECURE_PROXY_SSL_HEADER=` (empty) whenever Gunicorn is reachable without a trusted TLS reverse proxy.
  - **`GUNICORN_FORWARDED_ALLOW_IPS` (Gunicorn):** Controls which peer IPs Gunicorn trusts for its own `wsgi.url_scheme` and `REMOTE_ADDR` handling. Use `127.0.0.1` when host Nginx talks directly to host Gunicorn. When host Nginx proxies to the Docker Compose `web` container on `127.0.0.1:8000`, Docker bridge NAT rewrites the peer IP seen inside the container to the **Docker bridge gateway** (for example `172.17.0.1` or the Compose network gateway `172.x.0.1`), not `127.0.0.1`; set `GUNICORN_FORWARDED_ALLOW_IPS` to that bridge gateway IP/CIDR (or `172.16.0.0/12` on a host-loopback-bound stack) while keeping `BIND_ADDRESS=127.0.0.1`.
- **Privacy-safe logging:** Private pages and the proxy both send `Referrer-Policy: no-referrer` so browsers never attach private URLs or `?tester=` UUIDs to static or follow-up requests. `deploy/nginx.conf` defines `log_format playtest_safe` (omitting query strings and `$http_referer`), suppresses access logs on `/playtests/`, `/api/playtests/`, `/admin/playtests/`, and health probes via `map $uri $playtest_loggable` and `access_log off`, sets `log_not_found off`, and sets server-level `error_log` to `crit` (because Nginx appends raw client `Referer` headers to `error`-level entries on upstream or file errors; Django and Gunicorn emit sanitized HTTP error logs via `PlaytestPrivacyFilter`).

## 2. Scheduled Retention Purge (6-Month Expiry)

`MAINTENANCE_MAX_AGE_MINUTES` defaults to `1500` (25 hours) regardless of `PLAYTESTS_COLLECTION_ENABLED`. Whenever collection is enabled **or** stored runs/testers exist, `/readyz/` returns `503 degraded` until a successful `purge_playtests --apply` heartbeat exists and stays fresh (empty instances with collection disabled return `200 ok`).

- **Docker Compose:** The `maintenance` service in `docker-compose.yml` runs `purge_playtests --apply` in a bounded loop (default 25 runs/pass × 20 passes/cycle = up to 500 runs/cycle, configurable via `PURGE_LIMIT`, `PURGE_BATCH_SIZE`, `PURGE_TIME_BUDGET`, `PURGE_MAX_PASSES`, and `MAINTENANCE_INTERVAL_SECONDS`), then runs up to `SUMMARY_MAX_PASSES` (default 20) summary-rebuild passes (`rebuild_playtest_summaries --apply --limit 100 --time-budget 15 --after "$after"`), carrying `next_after` between passes and stopping as soon as `next_after` is `null` (or `complete` is `true`), verifies state with `playtest_status --check`, logs command name and exit code to stderr on any failure, and repeats hourly. Pending or permanently failed summaries warn without failing readiness.
- **Non-Docker hosts (cron):** Run the bounded purge and cursor-based summary-rebuild loops hourly and verify retention with `playtest_status --check`:

```cron
15 * * * * cd /srv/playtest-lab && p=0; while [ $p -lt 20 ]; do p=$((p+1)); .venv/bin/python manage.py purge_playtests --apply && break; rc=$?; echo "WARNING: purge_playtests failed (exit=$rc, pass=$p/20)" >&2; [ $p -eq 20 ] && exit 1; done && .venv/bin/python manage.py playtest_status --check
20 * * * * cd /srv/playtest-lab && a=0; p=0; while [ $p -lt 20 ]; do p=$((p+1)); out=$(.venv/bin/python manage.py rebuild_playtest_summaries --apply --limit 100 --time-budget 15 --after "$a") || { rc=$?; echo "WARNING: rebuild_playtest_summaries failed (exit=$rc, pass=$p/20)" >&2; exit 1; }; a=$(OUT="$out" .venv/bin/python -c 'import json,os; d=json.loads(os.environ["OUT"]); na=d.get("next_after"); print("" if (na is None or d.get("complete") is True) else na)') || { rc=$?; echo "WARNING: rebuild_playtest_summaries output parse failed (exit=$rc, pass=$p/20)" >&2; exit 1; }; [ -z "$a" ] && exit 0; done; echo "WARNING: rebuild_playtest_summaries incomplete after 20 passes (next_after=$a)" >&2; exit 1
```

## 3. PostgreSQL Backup and Restore

Keep backups encrypted, private, and on a retention schedule no longer than the 6-month privacy promise you disclose to players (or purge immediately on restore as below).

### Backup (`pg_dump`)

```bash
# Host PostgreSQL
pg_dump --format=custom --no-owner --no-acl "$DATABASE_URL" > "playtest-lab-$(date -u +%Y%m%dT%H%M%SZ).dump"

# Docker Compose
docker compose exec -T db pg_dump --format=custom --no-owner --no-acl -U "${POSTGRES_USER:-playtest}" "${POSTGRES_DB:-playtest_lab}" > "playtest-lab-$(date -u +%Y%m%dT%H%M%SZ).dump"
```

### Restore Into Quarantine, Purge Before Reopening

Older backups can contain runs that have already passed their 6-month `expires_at` deadline. Never restore a backup directly onto a publicly reachable instance with collection enabled.

1. **Quarantine the target environment:** Stop external traffic (block the proxy upstream) and keep `PLAYTESTS_COLLECTION_ENABLED=false`.
2. **Restore into a fresh database:**
   ```bash
   createdb playtest_lab_restore
   pg_restore --no-owner --no-acl --exit-on-error --dbname=playtest_lab_restore playtest-lab-TIMESTAMP.dump
   ```
3. **Run migrations and reconcile if needed:**
   ```bash
   python manage.py migrate --noinput
   ```
4. **Physically purge every run that expired since the backup was taken:**
   ```bash
   python manage.py purge_playtests --dry-run
   # Repeat --apply until complete=true (exit code 0):
   until python manage.py purge_playtests --apply; do :; done
   python manage.py playtest_status --check
   ```
5. **Reopen only after `playtest_status --check` succeeds and `/readyz/` returns `200 OK`:** Re-enable `PLAYTESTS_COLLECTION_ENABLED=true` (if applicable) and restore reverse-proxy traffic.
