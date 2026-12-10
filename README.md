# Playtest Lab

> **Status: Public Beta (v0.9.0-beta)** — Extracted from [GameTime Continuum (GTC)](https://gametimecontinuum.gg) as a standalone, MIT-licensed open-source reference server and telemetry contract. Validated in two live game builds (*The Awakening of Cthulhu* and *Lane Heroes*). Not yet feature-complete for general multi-engine drop-in SDKs — see [Roadmap](#roadmap).

**Playtest Lab** is a **consent-first, zero-PII, self-hostable game playtesting protocol and review server** built for independent game studios, game-development schools, and community game jams.

Most small studios face a bad bargain when testing a build: either ship blind, or drop in proprietary cloud analytics SDKs (Unity Analytics, GameAnalytics, Firebase) that fingerprint players, lock studios into closed clouds, and monetize behavioral data. Playtest Lab provides an open alternative you own and operate yourself.

---

## Core Design Principles

- **Explicit opt-in consent:** Players see what will be collected before any event is sent, can play without sharing, can stop and clear unsent local queues at any time, and can export their own local JSON playtest record.
- **Zero PII, zero fingerprinting:** No player names, emails, logins, hardware IDs, or cross-game tracking. Each tester receives a random UUID scoped strictly to one project + playtest round. Private review pages disable third-party scripts, search indexing (`noindex, nofollow`), and browser caching (`private, no-store`).
- **Verifiable retention & automated purge:** Detailed gameplay records expire **6 calendar months** after first ingestion (retries never extend expiry) and are physically purged by bounded management commands (`purge_playtests`), while preserving anonymized design decisions.
- **Collection off by default:** `PLAYTESTS_COLLECTION_ENABLED=false` globally, every playtest round starts paused, CORS accepts exact HTTPS build origins only (no wildcards), and collection identifiers grant write-only ingestion — never read access.
- **Evidence-driven design loop:** `design question -> build playtest -> gameplay evidence -> recorded decision -> next build`. Every summary reports sample size, partial coverage, and capture gaps instead of hiding missing data as zeros.

---

## What Is Included Today (Beta)

| Component | Path | What it does |
|---|---|---|
| **Open Event Contract (JSON Schema 2020-12)** | `contracts/playtests/` | Versioned batch schema (`v1`), payload/rate/quota limits (`limits.json`), 91 valid & 175 rejected test fixtures, and a zero-Django offline validator (`validate.py`). |
| **Durable Ingestion API** | `apps/playtests/receiver.py`, `ingestion.py` | `POST /api/playtests/v1/batches/` with idempotent batch receipts (`201`/`200`), per-event deduplication, content conflict rejection (`409`), strict rate/quota controls, and clock/sequence invariant checks. |
| **Private Review & Decision Log UI** | `apps/playtests/review.py`, `templates/playtests/` | Project-scoped reader/reviewer/operator access (Django + HTMX, works without JS), round summaries, chronological run timelines, JSON exports, and design decision logs. |
| **Retention & Operations Commands** | `apps/playtests/management/commands/` | `purge_playtests` (dry-run default, `--apply`), `playtest_status --check`, `reconcile_playtest_budget`, `rebuild_playtest_summaries`, plus `/healthz/` and `/readyz/`. |
| **Reference Game Adapters** | `apps/playtests/adapters/`, `contracts/playtests/` | Proven on two live games across Godot/Web, Android, and Unity prototypes: *The Awakening of Cthulhu* (`awakening-1` through `awakening-6`) and *Lane Heroes* (`laneheroes-1`). |

---

## Quickstart (Local Verification)

Requires Python 3.11+ and [`uv`](https://docs.astral.sh/uv/) (or standard `pip` + `venv`).

### 1. Run the offline contract self-test (no database required)

```bash
uv run --script contracts/playtests/validate.py --self-test
```

This verifies the JSON Schema 2020-12 contract against 91 valid batches, 175 invalid/adversarial cases, and reference game streams.

### 2. Run the Django test suite

```bash
uv run python manage.py check
uv run python manage.py test apps.playtests --noinput
```

*(Note: 10 multi-connection concurrency tests require PostgreSQL and are skipped automatically on SQLite; set `DATABASE_URL=postgres://...` to run the full PostgreSQL concurrency suite.)*

### 3. Run locally with Docker Compose (PostgreSQL + Gunicorn)

```bash
cp .env.example .env
docker compose up --build
```

Then create an operator account and open `http://localhost:8000/admin/` and `http://localhost:8000/playtests/`:

```bash
docker compose exec web python manage.py createsuperuser
```

---

## Architecture Overview

```text
Game Build (itch.io / Web / Desktop / Mobile)
  └─ Opt-in Consent UI + Bounded Offline Queue + Local JSON Export
       │  HTTPS POST /api/playtests/v1/batches/  (write-only collection_id, exact CORS)
       ▼
Playtest Lab Server (Django + PostgreSQL)
  ├─ Shared JSON Schema 2020-12 + Invariant Validator (idempotent receipts, 409 on conflict)
  ├─ Private Project-Scoped Review UI & Decision Log (reader / reviewer / operator)
  └─ Scheduled Retention Purge (6-month expiry + /readyz/ heartbeat check)
```

---

## Roadmap

Playtest Lab is currently an operational beta proven on two games. Planned open-source milestones:

1. **Generic Schema & Engine-Agnostic Core:** Generalize beyond game-specific adapters into an extensible core event spec any genre can adopt without writing custom server migrations.
2. **Drop-In Open Engine SDKs:** MIT-licensed client packages with built-in opt-in consent modals, offline retry queues, and local JSON export for **Godot 4**, **Unity**, and **Web/HTML5**.
3. **One-Command Self-Hosting & Documentation:** English/Spanish deployment guides, turnkey backup/purge setup, and low-cost VPS/Docker blueprints for small studios and classrooms.
4. **Community Pilots:** Open testing with indie studios, universities, and game jams across Latin America and globally.

---

## Origin & License

Created by **David Zurita** ([GameTime Continuum](https://gametimecontinuum.gg), Quito, Ecuador) to help independent teams and students test games with real players without surrendering player privacy.

Released under the [MIT License](LICENSE).
