## Summary

<!-- Describe what this PR changes and why. -->

## Verification

- [ ] `uv run --script contracts/playtests/validate.py --self-test`
- [ ] `DJANGO_DEBUG=true uv run python manage.py makemigrations --check --dry-run`
- [ ] `uv run python manage.py test apps --noinput` (note whether PostgreSQL concurrency tests ran)
- [ ] `uv run ruff check . && uv run ruff format --check .`
- [ ] `uv run python scripts/i18n.py check` (if user-facing strings changed)

## Privacy & Compatibility Checklist

- [ ] No real player data, production UUIDs, secrets, or private local paths added.
- [ ] Existing valid and invalid contract fixtures retain their wire semantics.
- [ ] New or changed user-facing strings use English source with `gettext` / `{% translate %}` and updated Spanish translations in `locale/es/LC_MESSAGES/django.po` + `.mo`.
- [ ] If adding an adapter, followed `docs/adding-an-adapter.md` (zero core/template/migration edits).
