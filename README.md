# Playtest Lab

[![CI](https://github.com/dzuritaa/playtest-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/dzuritaa/playtest-lab/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

> **Status: Pre-release ([v0.10.0-beta.3](https://github.com/dzuritaa/playtest-lab/releases/tag/v0.10.0-beta.3))** — MIT-licensed telemetry and private review for indie playtests. Includes a standard configurable adapter, an initial Unity 6 desktop SDK and developer CLI. Extracted from [GameTime Continuum (GTC)](https://gametimecontinuum.gg), with reference integrations in *The Awakening of Cthulhu* and *Lane Heroes*. Independent studio pilots remain to be completed.

**Playtest Lab** helps indie teams see which checkpoints players reach, inspect gameplay events, and record what to change in the next build. Self-host the server, keep your data, and integrate a Unity game using Inspector actions or C# with public JSON settings. Standard integrations need no Python code or Django templates.

Upgrading from beta 2? Read the [beta 3 upgrade and rollback notes](docs/versioning.md#upgrading-from-v0100-beta2-to-v0100-beta3) before switching the server or Unity package.

## Start here

[Tu primera partida en español](docs/inicio-rapido.md) · [Invita a jugadores externos](docs/playtests-externos.md)

**In this checkout** you can connect a [Unity 6 desktop or WebGL game](packages/unity/README.md#set-up-your-own-scene) or a [Godot 4 desktop game](packages/godot/README.md). On an HTTPS server, give players one revocable link to the game, instructions and an optional two-question survey. Players need no Lab account. The public beta 3 release predates these features.

**First time with Unity 6?** Start Docker, open a terminal in this folder and run:

```sh
docker compose -f docker-compose.local.yml up --build
```

1. Leave the terminal open. Go to [your local panel](http://127.0.0.1:8000/playtests/) and sign in with the **local** login printed beside **Login / Acceso**. Keep Docker logs private.
2. Select **Create a game**, enter a fictional title and choose **Prepare Unity test**. This creates the sample build and a paused seven-day test round with comments off.
3. Check the data label, select **Open round and enable uploads**, then **Download client configuration**.
4. [Play the Unity sample](packages/unity/README.md#install-and-connect) on this computer. Expect a complete run with `intro`, `movement` and `finish`. You can also [connect buttons in the Inspector](packages/unity/README.md#connect-buttons-without-writing-c).

This editable workspace uses Docker Compose v2 and port 8000. Use fictional data only. Press Ctrl+C to stop and repeat the command to resume. The local workspace and the read-only demo have separate volumes and share the same port, so run one at a time. These quick-start features require the server and Unity package from this checkout.

### Other ways to start

| I want to… | Go to | You need |
|---|---|---|
| **See it working** on my computer with fake data | [Try it in one command](#try-it-in-one-command) | Docker |
| **Connect my Unity game** to a server someone already runs (my school, my team, a hosted instance) | [Connect a Unity game](#connect-a-unity-game) | Unity 6 and an account on that server |
| **Invite players** to a game or download | [Player invitations](docs/invitations.md) | An open human round on an HTTPS server |
| **Offer self-service studios** | [Optional Cloud setup](docs/cloud.md) | HTTPS, a monitored contact, maintenance and SMTP |
| **Run my own server** for my team or my students | [Host the server](#host-the-server) | Docker Compose and a domain with HTTPS |

## Try it in one command

Requires Docker with Compose v2 and a free port **8000**. From this checkout:

```bash
docker compose -f docker-compose.demo.yml up --build
```

Open **http://127.0.0.1:8000/playtests/** and sign in with the throwaway operator login printed in the terminal. The **DEMO — synthetic data** banner marks a read-only Signal Garden panel: three fabricated runs (complete, partial with a gap, unfinished), a sample decision and a verified erasure. No Unity, `.env` edits or supplied secrets. Only the seeded synthetic rounds accept uploads; browser CORS origins are empty. This loopback HTTP configuration is for local evaluation only. The first build downloads images/dependencies; subsequent starts reuse the demo volumes and login. Rounds close after two days; reset the demo to start fresh.

To see a new run arrive, leave Compose running and use another terminal, then refresh the active round's review page:

```bash
docker compose -f docker-compose.demo.yml exec web python /demo/send_batch.py
```

The startup terminal also prints the public **Data label** URL (no login). Follow the label link on the active round or open that URL. Check the generated synthetic local record, then an intentionally undeclared custom event:

```bash
docker compose -f docker-compose.demo.yml exec web python -m playtest_lab.cli verify-export /demo-state/export-pass.json --label /demo-state/label.json
docker compose -f docker-compose.demo.yml exec web python -m playtest_lab.cli verify-export /demo-state/export-undeclared-event.json --label /demo-state/label.json
```

The first prints PASS (exit 0); the second prints FAIL with `undeclared_custom_event` (exit 1). The files are generated examples, not records of a human consent session. The check does not prove other game code is telemetry-free or what the operator stores/deletes.

Stop with Ctrl+C. Delete the demo database and disposable credentials:

```bash
docker compose -f docker-compose.demo.yml down -v
```

## Connect a Unity game

You do not need to install the server for this path. Register a studio if the server offers signup, or ask the operator for the **maintainer** role on your game.

1. Sign in at `/playtests/`, open the game and select **Configure a new build**. For an empty project choose **Prepare Unity test**. For a custom build, choose a question, name the build, review its checkpoints and create a synthetic round.
2. Review the data label, open the test round and download the final JSON. Follow the [Unity package guide](packages/unity/README.md). The connection page checks for the first upload automatically.
3. Create a separate round for human playtesters. Review the [data label](docs/data-label.md). On self-service projects, confirm the privacy controls in the panel. On managed projects, ask the operator to open the round. Import its **final** settings, rebuild the game and [create the invitation](docs/invitations.md).

The [standard telemetry guide](docs/standard-telemetry.md) covers custom events, reports and the developer CLI. For file-based configuration, CI and agents, see [the CLI and agent workflow](docs/agent-workflow.md); the [native CLI](https://github.com/dzuritaa/playtest-lab/releases) needs no Python.

## Host the server

`docker-compose.yml` requires real secrets—there are no insecure fallback passwords or secret keys—and `.env.example` ships with `DJANGO_DEBUG=false` so Gunicorn never boots with debug enabled.

```bash
cp .env.example .env
# Edit .env: set a random DJANGO_SECRET_KEY (48+ chars) and POSTGRES_PASSWORD.
# Keep DJANGO_DEBUG=false (never enable DEBUG in Gunicorn/Compose).
# Set DJANGO_ALLOWED_HOSTS, PUBLIC_BASE_URL (HTTPS) and PLAYTESTS_OPERATOR_CONTACT.
# Set PLAYTESTS_COLLECTION_ENABLED=true when ready to receive uploads.
docker compose up -d --build
docker compose exec web python manage.py createsuperuser
```

Configure TLS, per-IP rate limiting and backups using [operations](docs/operations.md) and the [reverse proxy guide](deploy/README.md). Open `/admin/` and `/playtests/` on your HTTPS domain.

Before collecting from people, set `PLAYTESTS_OPERATOR_CONTACT` to a monitored public HTTPS or mailto URL: it appears on every data label as the contact for deletion requests. Every round starts paused; use a separate synthetic round to check each integration. To let a team configure its own game, give its members the project **maintainer** role in admin; they cannot see other projects or operate the server.

Upgrading an existing installation? Read the [upgrade notes](docs/versioning.md#upgrade-notes-by-release) first.

## See it in 2 minutes

All screenshots use **synthetic Signal Garden data**, not human playtests or an external pilot.

| Rounds start paused | Partial data is labeled |
|---|---|
| ![Paused synthetic round: uploads rejected until the operator opens it.](docs/walkthrough/04-round-paused.png) | ![Run list showing a complete run, a partial run with gaps and a run with no confirmed ending.](docs/walkthrough/06-run-list.png) |
| **Decisions keep their limits** | **Erasure leaves only a hash** |
| ![Design decision with synthetic evidence, stated limitations and a follow-up check.](docs/walkthrough/07-design-decision.png) | ![Erasure ledger entry: round-scoped hash and expiry, no player data.](docs/walkthrough/10-erasure-ledger.png) |

Each round publishes a [data label](docs/data-label.md) players can check their export against (scheduled `standard-1` rounds). See the [synthetic label screenshot](docs/walkthrough/11-data-label.png), including its limits.

The [visual walkthrough](docs/walkthrough.md) covers setup, the player consent text, cohort summary, retention status and purge audit, with reproduction commands.

## Check a record without installing a server

[Download the verifier](docs/standard-telemetry.md#developer-cli) or run this from the checkout with `uv`. The first run downloads a Python dependency.

```sh
uv run --script contracts/playtests/verify_export.py --label contracts/playtests/label-1/label.json contracts/playtests/label-1/export-pass.json
```

Try `export-unbound.json` or `export-undeclared-event.json` in the same folder. These synthetic files show a limited check and a mismatch. The verifier checks the supplied record offline. It cannot prove what the host deleted or what other game code sent.

[Propose a change or object to a field](https://github.com/dzuritaa/playtest-lab/issues/new?template=proposal_or_objection.yml) with a fictional example. Keep player IDs, exports and deletion requests private.

## Core Design Principles

- **Explicit opt-in consent:** The Unity and Godot SDKs send and store nothing until the player chooses to share. Each game writes its own explanation of what is collected (the tutorial samples and Godot consent component show examples). Players can play without sharing, can stop and clear unsent local queues at any time, and can export their own local JSON playtest record.
- **No identity fields requested:** Closed schemas reject player names, emails, logins, and hardware IDs. Each tester gets a random UUID scoped strictly to one project + round. Optional free-text comments are redacted before storage (emails, phone numbers, URLs, and UUIDs replaced with `[redacted]` in `apps/playtests/comments.py`), purged with the run, and can be disabled per round (`comments_enabled=False`). Private review pages send a strict `Content-Security-Policy` (`default-src 'self'`, no inline scripts, `frame-ancestors 'none'`, `form-action 'self'`), `Referrer-Policy: no-referrer`, vendored HTMX 2.0.4 (zero third-party scripts), search indexing opt-out (`noindex, nofollow`), and browser caching opt-out (`private, no-store`), and strip private paths and referrers from HTTP/proxy logs.
- **Operator-verifiable 6-month retention & scheduled purge:** Detailed runs expire **6 calendar months** after first ingestion (retries never extend expiry) and are physically purged by `purge_playtests --apply` (run hourly by the Compose `maintenance` service or host cron), while preserving generalized design decisions. `/readyz/` and `playtest_status --check` fail closed whenever collection is enabled **or** stored runs/testers exist and the purge heartbeat is missing, failed/stalled, stale, or has overdue runs past `MAINTENANCE_MAX_AGE_MINUTES`, while staying healthy while a bounded, non-overdue purge backlog is actively progressing.
- **Fail-closed defaults:** `DJANGO_DEBUG=false`, `PLAYTESTS_COLLECTION_ENABLED=false`, every round starts paused, CORS accepts exact HTTPS origins only (validated at WSGI startup and `manage.py check`, no wildcards or cookies), and `collection_id` is a public write-only round address—never read access (see [Threat Model](docs/threat-model.md)).
- **Evidence-driven design loop:** `design question -> build playtest -> gameplay evidence -> recorded decision -> next build`. Summaries report sample size, partial coverage, and capture gaps. Pending, stale or failed summaries are unavailable: tables and exports mark them, aggregates exclude them and their denominators, and summary filters disclose excluded runs.

## What Is Included

| Component | Path | What it does |
|---|---|---|
| **Shared Envelope & Adapter Contracts** | `contracts/playtests/`, `adapters_builtin/` | Shared v1 envelope (`envelope.schema.json`), declarative built-in adapter catalog (`contracts/playtests/registry.json`), limits (`limits.json`), standard fixtures and an executable rejection corpus; optional reference packages preserve historical contracts, and a zero-Django offline validator (`validate.py`). |
| **Durable Ingestion API** | `apps/playtests/receiver.py`, `ingestion.py` | `POST /api/playtests/v1/batches/` with idempotent receipts (`201`/`200`), terminal erased-tester rejection (`410 tester_erased`), event deduplication, conflict rejection (`409`), comment redaction, quotas, per-run locks, incremental validation/summaries, and clock/sequence invariants. |
| **Standard Telemetry, Unity 6 & Godot 4 SDKs & CLI** | `playtest_lab/`, `packages/unity/`, `packages/godot/`, `apps/playtests/setup_views.py` | Configurable `standard-1` adapter with immutable per-build definitions, operator setup & public config downloads, Unity 6 desktop and WebGL SDK, [Godot 4 desktop SDK](packages/godot/README.md) (`0.2.0` in this checkout) with editor pairing, no-code scene components, checkpoints, custom events, consent controls and exports, and portable `playtest` CLI (`init`, `validate`, `doctor`). |
| **Pluggable Adapter Core** | `apps/playtests/adapter_api.py`, `apps/playtests/adapters/`, `adapters_builtin/` | Versioned adapter API and registry-driven adapters owning schema, rulesets, summaries, filters, and review templates with zero model `choices` or core edits needed for new games. The core ships `standard-1` (`playtest_lab/`); optional reference packages provide *The Awakening of Cthulhu* (`awakening-1`..`8`) and *Lane Heroes* (`laneheroes-1`) in `adapters_builtin`. |
| **Private Review UI (EN / ES)** | `apps/playtests/review.py`, `templates/playtests/`, `locale/es/` | Project-scoped reader/reviewer/maintainer/operator access (Django + vendored HTMX, works without JS), SQL-paginated rounds and runs, bounded cohort aggregation, streamed JSON exports, design decision logs, and English + Spanish UI localization. |
| **Operations, Retention & Deploy** | `apps/playtests/management/commands/`, `deploy/`, `docker-compose.yml` | `playtest_maintenance`, `purge_playtests`, audited `purge_playtest_telemetry`, hash-only `playtest_erasures`, `playtest_status --check`, `reconcile_playtest_budget`, `rebuild_playtest_summaries`, ID-preserving `import_playtest_config`, `/healthz/`, `/readyz/`, hardened multi-stage `Dockerfile`, Compose `migrate` + `maintenance` services, and reference Nginx edge proxy. |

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
  ├─ Private Project-Scoped Review UI & Decision Log (reader / reviewer / maintainer / operator, EN/ES)
  └─ Scheduled Retention Purge (6-month expiry + /readyz/ heartbeat check)
```

## Documentation

- [Product vision](PRODUCT_VISION.md) — who Playtest Lab serves, the problems it addresses and how to evaluate new features.
- [CLI and Agent Workflow](docs/agent-workflow.md) — self-defined observations, manifests, scoped credentials, dry-run/apply and reports.
- [Optional Reference Adapters](docs/reference-adapters.md) — core-only distribution, packages, upgrade preflight and rollback.

- [Standard Telemetry, CLI & Pilot Guide](docs/standard-telemetry.md) — configuring `standard-1` builds and rounds in the panel, report semantics, developer CLI, and pilot acceptance.
- [Unity 6 Package](packages/unity/README.md) — installing the Unity desktop SDK, consent/queue/export behavior, tutorial sample, and PlayMode tests.
- [Godot 4 Desktop SDK](packages/godot/README.md) — building or copying the Godot `0.2.0` addon from this checkout, editor pairing, no-code scene components, session-only runtime, custom events, and integration tests.
- [Architecture](docs/architecture.md) — module map, request flows, adapter registry, data model, retention, privacy, and security.
- [Threat Model & Data Integrity](docs/threat-model.md) — assets, trust boundaries, public `collection_id`, optional `Origin` / `require_browser_origin`, poisoning and quota-flooding mitigations.
- [Ingestion Internals](docs/ingestion.md) — lock hierarchy, incremental state, and concurrency guarantees.
- [Operations](docs/operations.md) — environment variables, Docker and non-Docker deployment, scheduled purge, readiness, and troubleshooting.
- [Adding an Adapter](docs/adding-an-adapter.md) — step-by-step guide and PR checklist for registering a new game.
- [Versioning & Compatibility](docs/versioning.md) — envelope vs. adapter versions, deprecation statuses, and legacy defaults.
- [Upgrading from `gtc-web`](docs/upgrading-from-gtc-web.md) — ID-preserving migration and live build cutover.
- [Deployment & Backups](deploy/README.md) — Nginx edge proxy, cron purge, `pg_dump`, and quarantine restore.
- [Governance](GOVERNANCE.md) — current maintainer, proposals and objections, contract decisions, and continuity limits.
- [Contributing](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Changelog](CHANGELOG.md) · [Code of Conduct](CODE_OF_CONDUCT.md)

## Contributing

Development setup, the offline contract self-test, the test suites (SQLite and PostgreSQL), linting and translations are in [CONTRIBUTING.md](CONTRIBUTING.md).

## Roadmap

1. **Independent indie pilots:** Validate the standard Unity integration in external games without server-code changes.
2. **Additional client platforms:** Evaluate persistent offline queues for WebGL and Godot and test mobile lifecycle handling.
3. **Independent agent acceptance:** Run the documented CLI workflow with an external developer and an LLM using only public documentation and a project credential.

## Origin & License

Created by **David Zurita** ([GameTime Continuum](https://gametimecontinuum.gg), Quito, Ecuador) so independent teams and students can test games with real players without surrendering player privacy.

Released under the [MIT License](LICENSE).
