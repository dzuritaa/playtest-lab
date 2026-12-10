# Deployment & Operations Notes

## 1. Reverse Proxy as the Abuse-Protection Front Door

Playtest Lab runs Gunicorn on `127.0.0.1:8000` by default and expects a reverse proxy (see [nginx.conf](nginx.conf)) in front of it.

Why the proxy is required in production:

- **Per-client-IP rate limiting before Django/PostgreSQL:** The application's global rate limiter (`240/min`) is a last-resort database circuit breaker, not edge abuse protection. The Nginx sample enforces `4 req/s` (`burst=16`) per client IP on `POST /api/playtests/v1/batches/` and `5 req/m` on login routes before requests reach Gunicorn or SQL.
- **64 KB body cap and timeouts:** `client_max_body_size 64k` and `client_body_timeout 10s` on `/api/playtests/v1/batches/` reject oversized or slow uploads before tying up sync Gunicorn workers.
- **TLS termination and trusted proxy headers:** Nginx terminates TLS 1.2/1.3 and overwrites `X-Forwarded-Proto` with `$scheme`. Keep `GUNICORN_FORWARDED_ALLOW_IPS` restricted to the proxy's address (default `127.0.0.1` for host Nginx, or the proxy container IP/subnet in Docker) and match `DJANGO_SECURE_PROXY_SSL_HEADER=HTTP_X_FORWARDED_PROTO,https`.
- **Privacy-safe logging:** Access logs are disabled on `/api/playtests/v1/batches/` and `/playtests/` so project, run, and tester UUIDs are never retained outside the 6-month purge window. Inside Django and Gunicorn, `PlaytestPrivacyFilter` scrubs private paths and exception text.

## 2. Scheduled Retention Purge (6-Month Expiry)

When `PLAYTESTS_COLLECTION_ENABLED=true`, `MAINTENANCE_MAX_AGE_MINUTES` defaults to `1500` (25 hours) and `/readyz/` returns `503 degraded` until a successful `purge_playtests --apply` heartbeat exists and stays fresh.

- **Docker Compose:** The `maintenance` service in `docker-compose.yml` runs `purge_playtests --apply` in a bounded loop until complete, verifies state with `playtest_status --check`, and repeats hourly (`MAINTENANCE_INTERVAL_SECONDS=3600`).
- **Non-Docker hosts (cron):** Run the bounded purge loop hourly and verify with `playtest_status --check`:

```cron
15 * * * * cd /srv/playtest-lab && .venv/bin/python -c 'import subprocess,sys; [sys.exit(0) for _ in range(20) if subprocess.run([".venv/bin/python","manage.py","purge_playtests","--apply"]).returncode==0]' && .venv/bin/python manage.py playtest_status --check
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
