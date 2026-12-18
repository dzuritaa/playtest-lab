# Contributing to Playtest Lab

Thank you for contributing to Playtest Lab. Keep changes focused, preserve wire compatibility for published adapters, and never commit real player data or credentials.

## Development Setup

Requires Python 3.11+ and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/dzuritaa/playtest-lab.git
cd playtest-lab
uv sync --frozen
```

Optional local `.env` for interactive development (`config/settings.py` reads `.env` only when `DJANGO_ENV=development` or `DJANGO_DEBUG=true` is exported in your shell environment—putting `DJANGO_ENV=development` only inside `.env` does not trigger loading it; `.env.example` keeps `DJANGO_DEBUG=false`, so set `DJANGO_DEBUG=true` only when running bare-metal local `manage.py runserver`, never in Docker Compose):

```bash
cp .env.example .env
export DJANGO_ENV=development
```

Run a local development server (bare metal only, never in Docker Compose or Gunicorn):

```bash
DJANGO_DEBUG=true uv run python manage.py migrate
DJANGO_DEBUG=true uv run python manage.py runserver
```

Never commit `.env` or local SQLite databases.

## Verification Commands

Run these before opening a pull request (set `PYTHONDONTWRITEBYTECODE=1` to keep the tree clean):

### 1. Offline contract self-test

```bash
PYTHONDONTWRITEBYTECODE=1 uv run --script contracts/playtests/validate.py --self-test
```

Expected output (including stream checks and adapter hooks):

```json
{"input": "self-test", "valid": true, "valid_batches": 2, "rejected_cases": 9, "adapters": ["standard-1"], "streams": 2, "adapter_checks": []}
```

### 2. Django checks and migration consistency

```bash
PYTHONDONTWRITEBYTECODE=1 DJANGO_DEBUG=true uv run python manage.py check
PYTHONDONTWRITEBYTECODE=1 DJANGO_DEBUG=true uv run python manage.py makemigrations --check --dry-run
```

### 3. Test suite (SQLite and PostgreSQL)

SQLite (fast local loop; skips PostgreSQL-only row-lock concurrency tests):

```bash
PYTHONDONTWRITEBYTECODE=1 PLAYTESTS_ADAPTER_REGISTRIES=adapters_builtin uv run python manage.py test --noinput
```

PostgreSQL (full suite with 0 skipped tests and coverage floor check, matching CI):

```bash
DATABASE_URL=postgres://playtest:password@127.0.0.1:5432/playtest_lab \
  PYTHONDONTWRITEBYTECODE=1 PLAYTESTS_ADAPTER_REGISTRIES=adapters_builtin uv run coverage run manage.py test --noinput && \
  PYTHONDONTWRITEBYTECODE=1 uv run coverage run --append -m unittest discover -s tests -v && \
  PYTHONDONTWRITEBYTECODE=1 uv run coverage report
```

### 4. Lint, formatting, type checking, and dependency audit

```bash
uv run ruff check .
uv run ruff format --check .
PYTHONDONTWRITEBYTECODE=1 uv run mypy
PYTHONDONTWRITEBYTECODE=1 uv export --frozen --no-emit-project --quiet -o /tmp/playtest-lab-reqs.txt && \
  uv run pip-audit --require-hashes --disable-pip -r /tmp/playtest-lab-reqs.txt && \
  rm -f /tmp/playtest-lab-reqs.txt
```

### 5. Translations (i18n)

Install GNU gettext (`xgettext`, `msgmerge`) to run the same translation check as CI. Management command `help` must use plain `gettext`, since lazy strings are incompatible with argparse on Python 3.13.

English is the source language for code, templates, and documentation; Spanish (`es`) ships as a compiled locale. If you add or edit user-facing strings:

1. Wrap strings in `gettext`/`gettext_lazy` (Python) or `{% translate %}`/`{% blocktranslate %}` (templates).
2. Add or update the Spanish translation in `locale/es/LC_MESSAGES/django.po`.
3. Recompile and verify catalog sync:
   ```bash
   PYTHONDONTWRITEBYTECODE=1 uv run python scripts/i18n.py compile
   PYTHONDONTWRITEBYTECODE=1 uv run python scripts/i18n.py check --with-makemessages
   ```

## Adding a Game Adapter

New games and contract versions register declaratively through an external registry (`PLAYTESTS_ADAPTER_REGISTRIES`) or `adapters_builtin/registry.json` (for reference games) without editing core ingestion, models, migrations, or generic templates. Follow the full walkthrough and PR checklist in [docs/adding-an-adapter.md](docs/adding-an-adapter.md).

## Commit and Pull Request Guidelines

- Keep commits small and single-purpose with clear imperative summaries.
- Preserve wire compatibility for every fixture listed in `adapters_builtin/registry.json` (see [docs/versioning.md](docs/versioning.md)).
- Never include real player telemetry, production UUIDs, or private local paths in fixtures or docs.
- Fill out the pull request checklist and note whether you ran the PostgreSQL test suite.
- For security or privacy vulnerabilities, do **not** open a PR or public issue—follow [SECURITY.md](SECURITY.md).
