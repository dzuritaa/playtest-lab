# Optional reference-game adapters and upgrades

A new server and the native CLI require only `standard-1`. Its registry is `contracts/playtests/registry.json`; it uses the same shared transport and registry machinery as optional adapters. Reference game modules are never selected by request-supplied import paths.

## Install a reference package

Build archives with `uv run python scripts/build_reference_packages.py`, or obtain them from the distribution workflow's artifacts. Extract the required trusted archive beside `manage.py` (preserving relative paths). Enable its registry:

```sh
PLAYTESTS_ADAPTER_REGISTRIES='["adapters_builtin/awakening.registry.json"]'
# Lane Heroes:
PLAYTESTS_ADAPTER_REGISTRIES='["adapters_builtin/laneheroes.registry.json"]'
# Both archives:
PLAYTESTS_ADAPTER_REGISTRIES='["adapters_builtin/awakening.registry.json","adapters_builtin/laneheroes.registry.json"]'
```

Each archive contains its implementation, schema fixtures and namespaced templates. They are trusted Python packages installed by the operator, never by an inbound event or a developer manifest. Restart workers after configuration changes. Source checkouts also retain `PLAYTESTS_ADAPTER_REGISTRIES=adapters_builtin` as a compatibility shortcut loading both reference games.

The default Docker image removes reference code and contracts. For a historical installation using the repository Compose stack, set both:

```dotenv
PLAYTESTS_REFERENCE_GAMES=true
PLAYTESTS_ADAPTER_REGISTRIES=["adapters_builtin"]
```

`PLAYTESTS_REFERENCE_GAMES` is a build argument; rebuild the image before migration/restart. Operators consuming a prebuilt core image must build the reference-enabled variant or build a derived image containing the required archives and registry settings. Merely setting the runtime registry variable cannot restore files absent from the image.

## Awakening 0.16.0

Install the updated Awakening package before registering a new build with `awakening-9` and `alignment-14`. The [v9 contract](../contracts/playtests/awakening-9/README.md) records Vale's trail, occult knowledge, active circles and containment. Filter out migrated campaigns when studying the first relic.

## Awakening 0.12.0 through 0.15.1

Use `awakening-8` with the ruleset for the game version listed in the [v8 contract](../contracts/playtests/awakening-8/README.md). Create fresh build and round IDs for each new release. Existing `awakening-7` builds retain `alignment-8` or `alignment-9`. The v8 contract records the choices offered on each narrative page and the subset the player could afford. A missing action can reflect incomplete capture.

For `alignment-11` through `alignment-13`, update both the registry and the schema before importing builds. The beta 3 archive only supports `alignment-10` on v8. The adapter ID alone cannot distinguish those packages. Run the receiver and import tests from the source checkout with the Awakening registry enabled.

```sh
PLAYTESTS_ADAPTER_REGISTRIES=adapters_builtin/awakening.registry.json python manage.py test apps.playtests.test_awakening8 apps.playtests.test_import_config
```

These tests use a temporary database and exercise browser origin checks, paused collection, receipt retries, replay and private review. Keep v8 installed while any stored build uses it.

## Upgrade without losing historical access

1. Back up the database and note the current image/version and registry configuration.
2. Run `manage.py playtest_adapters --check` in the existing source installation. If upgrading from a version without that command, inspect distinct `PlaytestBuild.adapter` values using its Django shell, or run the new code's preflight against a restored backup first.
3. Install all packages required by stored builds in the replacement distribution, configure their registries, then run the preflight again. The JSON lists installed, required and missing IDs. It is read-only and considers every build, including historical builds with no remaining runs.
4. Run the forward migrations and `manage.py check --database default`, then start the replacement server. WSGI startup also refuses missing stored adapters with `playtests.E012`; malformed packages remain `E011`. Fresh databases without the builds table can still migrate.
5. Verify ingestion, private reads/exports and replay with the installed adapters before switching traffic.

Keep adapter IDs, rulesets, schemas, summary versions and published migration history unchanged. Legacy messages omitting `adapter` still resolve to `awakening-1` when its package is installed; otherwise they are rejected as unsupported. New clients explicitly send `standard-1`. No historical telemetry is rewritten or deleted by this separation.

Rollback restores the previous code/image and matching registries. Migration `0010` only adds the credential table: leave that additive table in place when rolling application code back. Reversing it would delete issued credential records and requires provisioning them again. Do not reverse `0009` or rewrite published migrations.

## Development checks

```sh
# Core only:
uv run python contracts/playtests/validate.py --self-test
uv run python manage.py test apps.playtests.test_remote --noinput
# Historical contracts and the complete reference-enabled suite:
uv run python contracts/playtests/validate.py --registry adapters_builtin --self-test
PLAYTESTS_ADAPTER_REGISTRIES=adapters_builtin uv run python manage.py test --noinput
uv run python -m unittest discover -s tests -v
```

The distribution test starts an isolated copy without reference files, then extracts each optional archive and validates the historical batch fixtures. PostgreSQL additionally tests concurrent apply retries; SQLite skips row-lock proofs.
