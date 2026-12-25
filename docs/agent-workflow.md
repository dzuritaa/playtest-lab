# Configure a playtest from the CLI

The developer defines the observations. `standard-1` accepts their own checkpoints, custom events and typed properties; no Awakening or Lane Heroes adapter is needed. The CLI uses a versioned manifest and project-scoped API credentials. The private panel remains available and uses the same configuration operations.

## Operator provisioning

Install the server, apply migrations (including `0010_project_access_tokens`), configure its public URL and scheduled maintenance, and explicitly enable server-wide collection when ready. A fresh installation includes standard telemetry only.

On the server, provision a project and a credential:

```sh
uv run python manage.py playtest_access create \
  --studio "Example studio" --game "My game" --label "Development agent" \
  --scope read_configure --days 30 --output /secure/development.token
```

The JSON result contains the project ID, credential ID and expiry. The secret is written once into a new mode-0600 file, never stdout or the database. Transfer it privately to the developer. `--project <project-id>` issues another credential for an existing project. Scopes are `read`, `configure`, and `read_configure`; credentials expire and are restricted to exactly one project. `configure` can create standard builds/rounds, open or resume synthetic (`is_test: true`) `standard-1` rounds, pause any `standard-1` round of that project, and export public configuration. Opening or resuming human rounds (`is_test: false`) requires the dashboard or operator admin. `read` can inspect round status and aggregate reports.

Revoke a credential locally:

```sh
uv run python manage.py playtest_access revoke <token-id>
```

Provisioning requires operator access to the server. It does not give an agent server-wide privileges or access to other projects. Existing session-based panel permissions remain unchanged.

## Author and apply a manifest

`playtest` below means the native executable. Contributors can substitute `uv run python scripts/playtest.py`.

```sh
playtest init --manifest --server-url https://playtests.example.com \
  --project-id <project-id>
playtest schema --json
playtest validate playtest.spec.json --json
```

`init --manifest` writes a new `playtest.spec.json` with generated build/round UUIDs and a closing date seven days ahead. It makes no network requests and never overwrites an existing file. Edit its build revision, design question, checkpoints, events and fields. The existing `init --from configuration.json` command still initializes the public client settings.

New manifests start with `round.is_test` set to `true` and `round.comments_enabled` set to `false`. For a human playtest, create a separate round with `is_test` set to `false`. To store free-text comments, set `comments_enabled` to `true` before creating the round. Older manifests can omit that field. On this server, omission disables comment storage for new rounds and preserves the setting on retries. Older servers with a closed schema may reject the new field. Upgrade the server before relying on the new default.

The schema is closed and versioned (`manifest_version: 1`). It embeds the existing telemetry definition schema: up to 32 checkpoints, 24 events, eight properties per event and 96 properties per build. Field types are boolean, bounded integer/number, or a predefined enum. Arbitrary code and undeclared properties are rejected. New rounds must close within the next 30 days. Credentials never belong in the manifest or public Unity configuration.

```sh
export PLAYTEST_TOKEN_FILE=/secure/development.token
playtest apply playtest.spec.json --dry-run --json
playtest apply playtest.spec.json --json
```

`--token-file <path>` is an alternative to the environment variable. Only the path is an argument, never the secret value. HTTPS is required except for localhost. Redirects are rejected, including authenticated redirects.

Dry-run validates against the current database and reports `create`, `create_paused` or `unchanged` without writing. Actual apply creates the build and paused round in one transaction. Stable UUIDs make repeat requests idempotent, including concurrent retries. A reused UUID with different context returns `build_conflict` or `round_conflict`; generate a new build ID when changing its definition, and a new round ID for a new playtest. Dry-run does not reserve resources, so actual apply validates again.

## Connect, collect and inspect

Use the round UUID from the manifest or the `apply` result:

```sh
playtest config export <round-id> --output configuration.json --json
playtest round open <round-id> --json
playtest status <round-id> --json
playtest report <round-id> --json
playtest round pause <round-id> --json
```

For a human round (`is_test: false`), `playtest round open` returns `403 operator_required`: an operator opens managed rounds. On [Cloud projects](cloud.md), a maintainer can also open or resume the round after reviewing the label and confirming the player controls. Re-export the **FINAL** settings to a new file once open.

These commands read `playtest.spec.json` by default; use `--manifest <path>` for another file. Export refuses to overwrite files. Import `configuration.json` into Unity and assign it to `PlaytestClient.Configuration`; instrument your own game following [the SDK guide](../packages/unity/README.md). Only player opt-in enables SDK capture. Opening a round never overrides the server-wide collection switch, a disabled project, retention readiness, or browser origin restrictions. `status` reports round-level acceptance (`collection_error` returns `retention_paused` when uploads are blocked by overdue or failed retention maintenance, and `origin_not_allowlisted` when the round's browser origin is not allowed) and received runs; `doctor` checks `/readyz/` first and, when a hardened proxy restricts `/readyz/` (`403`/`404`), falls back to the round's public `label.json` to verify reachability and round IDs without claiming readiness was verified. A closed/revoked round cannot be reopened; create another round.

Reports use the same bounded aggregation as the panel, hide expired records and keep synthetic and human rounds separate. Check [capture coverage](standard-telemetry.md#reading-capture-coverage) before interpreting metrics. Use `observed_runs` as the denominator and report `complete_runs`, `partial_runs` and `runs_with_gaps` separately. Never divide `finished` by `started` to infer a completion rate. If an older server omits a count, treat it as unknown. Reports cannot establish enjoyment or comprehension.

For offline analysis without a project token, use the panel's [Download aggregates only](standard-telemetry.md#downloading-round-results) file. It omits the CLI response's round ID. Review small groups and sensitive metric names before sharing the file with any third party.

## Agent contract

Read `schema` before generating a manifest. Validate locally, inspect dry-run, then apply only the intended configuration. Collection is opened with a separate explicit command. Do not mutate identifiers to evade an unexplained conflict. First check which existing resource differs. Keep synthetic checks in `is_test: true` rounds; make a separate round for people.

With `--json`, successful command results go to stdout and errors to stderr. New manifest/API errors use `error.code`, `error.path`, `error.message`, and `error.retryable`. An error path is a JSON pointer; no event property values or credentials are included. Existing batch-validation error strings remain compatible. Exit codes remain 0 success, 1 invalid input/local file or rejected API request, 2 usage, and 3 network/readiness or retryable API failure. The CLI does not automatically retry writes: retain the same manifest/IDs when retrying.

Useful errors include `manifest_invalid`, `definition_invalid`, `round_window_invalid`, `build_conflict`, `round_conflict`, `authentication_required`, `scope_denied`, `operator_required`, `round_unavailable`, and `storage_unavailable`. The API authenticates only bearer tokens; browser cookies cannot authenticate its calls. A collection ID is public and cannot read or configure anything.

See [Signal Garden](../examples/signal-garden/README.md) for the independent synthetic integration and external pilot acceptance checklist.

## Connecting Unity or Godot without a CLI credential

A maintainer can generate a 15-minute `editor` token in the panel. The server checks the issuer's active permissions on every request. **Revoke editor token** or issuing a replacement invalidates the previous pairing for that user and project. Never put this token in a game, link, screenshot or tracked file.

Under `/api/playtests/v1/projects/<project-id>/rounds/`, use the bearer token to list up to 100 recent open standard rounds with `GET`, read `GET <round-id>/config/`, or send `POST <round-id>/probe/` to an accepting synthetic round. The server generates a run with up to three declared checkpoints. Repeated probes use one synthetic tester slot per round. Browser-only rounds require playing the actual web build. Editor tokens cannot change collection, apply a manifest or read reports.
