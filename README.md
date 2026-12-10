# Playtest Lab

[![CI](https://github.com/dzuritaa/playtest-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/dzuritaa/playtest-lab/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

> **Status: Development (0.10.0.dev0)** — Standalone, MIT-licensed telemetry contract and private review server extracted from [GameTime Continuum (GTC)](https://gametimecontinuum.gg). Validated on two live games (*The Awakening of Cthulhu* and *Lane Heroes*). Engine SDK packages are out of scope for now — see [Roadmap](#roadmap).

**Playtest Lab** is a **consent-first, self-hostable game playtesting telemetry protocol and review server** built for independent studios, game-development schools, and community game jams.

## Core Design Principles

- **Explicit opt-in consent:** Players see what is collected before any event is sent, can play without sharing, can stop and clear unsent local queues at any time, and can export their own local JSON playtest record.
- **No identity fields requested:** Closed schemas reject player names, emails, logins, and hardware IDs. Each tester gets a random UUID scoped strictly to one project + round. Optional free-text comments are redacted before storage (emails, phone numbers, URLs, and UUIDs replaced with `[redacted]` in `apps/playtests/comments.py`), purged with the run, and can be disabled per round (`comments_enabled=False`). Private review pages send a strict `Content-Security-Policy` (`default-src 'self'`, no inline scripts, `frame-ancestors 'none'`, `form-action 'self'`), `Referrer-Policy: no-referrer`, vendored HTMX 2.0.4 (zero third-party scripts), search indexing opt-out (`noindex, nofollow`), and browser caching opt-out (`private, no-store`), and strip private paths and referrers from HTTP/proxy logs.
- **Verifiable 6-month retention & scheduled purge:** Detailed runs expire **6 calendar months** after first ingestion (retries never extend expiry) and are physically purged by `purge_playtests --apply` (run hourly by the Compose `maintenance` service or host cron), while preserving generalized design decisions. `/readyz/` and `playtest_status --check` fail closed whenever collection is enabled **or** stored runs/testers exist and the purge heartbeat is missing, failed/stalled, stale, or has overdue runs past `MAINTENANCE_MAX_AGE_MINUTES`, while staying healthy while a bounded, non-overdue purge backlog is actively progressing.
- **Fail-closed defaults:** `DJANGO_DEBUG=false`, `PLAYTESTS_COLLECTION_ENABLED=false`, every round starts paused, CORS accepts exact HTTPS origins only (validated at WSGI startup and `manage.py check`, no wildcards or cookies), and `collection_id` is a public write-only round address—never read access (see [Threat Model](docs/threat-model.md)).
- **Evidence-driven design loop:** `design question -> build playtest -> gameplay evidence -> recorded decision -> next build`. Summaries report sample size, partial coverage, and capture gaps. Pending, stale or failed summaries are unavailable: tables and exports mark them, aggregates exclude them and their denominators, and summary filters disclose excluded runs.

## What Is Included

| Component | Path | What it does |
|---|---|---|
| **Shared Envelope & Adapter Contracts** | `contracts/playtests/`, `adapters_builtin/` | Shared v1 envelope (`envelope.schema.json`), declarative built-in adapter catalog (`adapters_builtin/registry.json`), limits (`limits.json`), 97 valid batches and an executable rejection corpus across 7 adapters, and a zero-Django offline validator (`validate.py`). |
| **Durable Ingestion API** | `apps/playtests/receiver.py`, `ingestion.py` | `POST /api/playtests/v1/batches/` with idempotent receipts (`201`/`200`), terminal erased-tester rejection (`410 tester_erased`), event deduplication, conflict rejection (`409`), comment redaction, quotas, per-run locks, incremental validation/summaries, and clock/sequence invariants. |
| **Pluggable Adapter Core** | `apps/playtests/adapter_api.py`, `apps/playtests/adapters/`, `adapters_builtin/` | Versioned adapter API and registry-driven adapters owning schema, rulesets, summaries, filters, and review templates with zero model `choices` or core edits needed for new games. Ships *The Awakening of Cthulhu* (`awakening-1`..`6`) and *Lane Heroes* (`laneheroes-1`) in the separate `adapters_builtin` package. |
| **Private Review UI (EN / ES)** | `apps/playtests/review.py`, `templates/playtests/`, `locale/es/` | Project-scoped reader/reviewer/operator access (Django + vendored HTMX, works without JS), SQL-paginated rounds and runs, bounded cohort aggregation, streamed JSON exports, design decision logs, and English + Spanish UI localization. |
| **Operations, Retention & Deploy** | `apps/playtests/management/commands/`, `deploy/`, `docker-compose.yml` | `playtest_maintenance`, `purge_playtests`, audited `purge_playtest_telemetry`, hash-only `playtest_erasures`, `playtest_status --check`, `reconcile_playtest_budget`, `rebuild_playtest_summaries`, ID-preserving `import_playtest_config`, `/healthz/`, `/readyz/`, hardened multi-stage `Dockerfile`, Compose `migrate` + `maintenance` services, and reference Nginx edge proxy. |

## Quickstart

Requires Python 3.11+ and [`uv`](https://docs.astral.sh/uv/).

### 1. Run the offline contract self-test (no database required)

```bash
uv run --script contracts/playtests/validate.py --self-test
```

Checks all 7 registered adapters against 97 valid batches, 223 rejected/adversarial cases, and 26 streams. Adapter-specific self-check hooks report their names in `adapter_checks`.

```json
{"input": "self-test", "valid": true, "valid_batches": 97, "rejected_cases": 223, "adapters": ["awakening-1", "awakening-2", "awakening-3", "awakening-4", "awakening-5", "awakening-6", "laneheroes-1"], "streams": 26, "adapter_checks": ["awakening-1"]}
```

### 2. Run checks, tests, and local development server

```bash
uv sync --frozen
DJANGO_DEBUG=true uv run python manage.py check
uv run python manage.py test --noinput
```

Set `DATABASE_URL=postgres://...` to include the PostgreSQL-only concurrency tests (which skip automatically on SQLite).

For bare-metal local development with `runserver` (never in Docker Compose or Gunicorn), pass `DJANGO_DEBUG=true` in the command, or export `DJANGO_ENV=development` in your shell so `config/settings.py` reads a local `.env` file (putting `DJANGO_ENV=development` inside `.env` alone does not trigger loading `.env`):

```bash
DJANGO_DEBUG=true uv run python manage.py migrate
DJANGO_DEBUG=true uv run python manage.py runserver
# Or with a local .env file:
# export DJANGO_ENV=development
# uv run python manage.py runserver
```

### 3. Run with Docker Compose (PostgreSQL + Gunicorn + Purge)

`docker-compose.yml` requires real secrets—there are no insecure fallback passwords or secret keys—and `.env.example` ships with `DJANGO_DEBUG=false` so Gunicorn never boots with debug enabled.

```bash
cp .env.example .env
# Edit .env: set a random DJANGO_SECRET_KEY (48+ chars) and POSTGRES_PASSWORD.
# Keep DJANGO_DEBUG=false (never enable DEBUG in Gunicorn/Compose).
# For local HTTP without a reverse proxy, also set:
#   DJANGO_DEBUG=false
#   DJANGO_SECURE_SSL_REDIRECT=false
#   DJANGO_SESSION_COOKIE_SECURE=false
#   DJANGO_CSRF_COOKIE_SECURE=false
#   DJANGO_SECURE_HSTS_SECONDS=0
#   DJANGO_SECURE_PROXY_SSL_HEADER=
docker compose up -d --build
docker compose exec web python manage.py createsuperuser
```

Open `http://127.0.0.1:8000/admin/` and `http://127.0.0.1:8000/playtests/`. For production TLS, per-IP rate limiting, and backups, place `deploy/nginx.conf` in front and follow [docs/operations.md](docs/operations.md) and [deploy/README.md](deploy/README.md).

## Upgrading from v0.9.0-beta

Back up the published installation, retain `apps.alumni` as a migrations-only installed app, run the forward migrations, and rebuild derived summaries. Migration `playtests.0008` backfills/indexes round-scoped tester erasure digests and adds optional project rate/budget overrides editable in admin. Wire ceilings remain fixed; operational policy may be raised or lowered within validated bounds (see [ingestion policy](docs/ingestion.md#operator-policy)). The migrations redact comments stored by v0.9.0-beta and drop the unused `Studio.owner` / `Studio.members` fields. Follow [Upgrading a published standalone installation](docs/versioning.md#upgrading-a-published-standalone-installation), including the warning for unpublished databases with rewritten initial migrations.

## Architecture Overview

```text
Game Build (itch.io / Web / Desktop / Mobile)
  └─ Opt-in Consent UI + Bounded Offline Queue + Local JSON Export
       │  HTTPS POST /api/playtests/v1/batches/  (write-only collection_id, exact CORS)
       ▼
Reverse Proxy (deploy/nginx.conf: TLS, per-IP rate limit, 64 KB body cap)
       │
       ▼
Playtest Lab Server (Django 5.2 + PostgreSQL + Vendored HTMX)
  ├─ Shared v1 Envelope + Adapter Registry (adapters_builtin/registry.json + external registries)
  ├─ Transactional Ingestion (idempotent receipts, comment redaction, 409 conflicts)
  ├─ Private Project-Scoped Review UI & Decision Log (reader / reviewer / operator, EN/ES)
  └─ Scheduled Retention Purge (6-month expiry + /readyz/ heartbeat check)
```

## Documentation

- [Architecture](docs/architecture.md) — module map, request flows, adapter registry, data model, retention, privacy, and security.
- [Threat Model & Data Integrity](docs/threat-model.md) — assets, trust boundaries, public `collection_id`, optional `Origin` / `require_browser_origin`, poisoning and quota-flooding mitigations.
- [Ingestion Internals](docs/ingestion.md) — lock hierarchy, incremental state, and concurrency guarantees.
- [Operations](docs/operations.md) — environment variables, Docker and non-Docker deployment, scheduled purge, readiness, and troubleshooting.
- [Adding an Adapter](docs/adding-an-adapter.md) — step-by-step guide and PR checklist for registering a new game.
- [Versioning & Compatibility](docs/versioning.md) — envelope vs. adapter versions, deprecation statuses, and legacy defaults.
- [Upgrading from `gtc-web`](docs/upgrading-from-gtc-web.md) — ID-preserving migration and live build cutover.
- [Deployment & Backups](deploy/README.md) — Nginx edge proxy, cron purge, `pg_dump`, and quarantine restore.
- [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Changelog](CHANGELOG.md) · [Code of Conduct](CODE_OF_CONDUCT.md)

## Roadmap

1. **Drop-In Open Engine SDKs:** MIT-licensed client packages with opt-in consent modals, offline retry queues, and local JSON export for **Godot 4**, **Unity**, and **Web/HTML5**.
2. **Additional Reference Adapters:** Ready-made templates for common genres beyond strategy and lane combat.
3. **Community Pilots:** Open testing with indie studios, universities, and game jams across Latin America and globally.

## Origin & License

Created by **David Zurita** ([GameTime Continuum](https://gametimecontinuum.gg), Quito, Ecuador) so independent teams and students can test games with real players without surrendering player privacy.

Released under the [MIT License](LICENSE).
