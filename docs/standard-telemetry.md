# Standard telemetry for indie playtests

Use [Unity C#](../packages/unity/README.md) or [Godot 4 desktop GDScript](../packages/godot/README.md) with a public JSON configuration and a self-hosted server. Python adapters remain available for advanced game-specific rules or reports. The first standard release targets development and bounded playtest rounds, not continuous production analytics.

## One complete first playtest

For the Unity sample, [start the editable local workspace](../README.md#start-here) and choose **Prepare Unity test** to create a build and paused synthetic round together. Continue at step 5.

For a custom build on your team's server:

1. Sign in at `/playtests/` as an operator and select **Create a game**.
2. Enter the game title. If there are no studios yet, leave the studio name blank to use the title or enter another name. Otherwise, select or create a studio. Both names appear on the public label.
3. Choose **Create game and configure build**. Choose a question and review the suggested checkpoints. The build label doubles as the export identifier if the revision is blank. Keep `intro`, `movement`, `finish` for the Unity tutorial. Expand **Custom events** only if you need to define events or properties.
4. Enter a design question and a closing window of 1–30 days. Leave both boxes unchecked for a synthetic test with comment storage off. For a web build, enter its HTTPS origin under **Web build settings**. Rounds begin paused.
5. Check the public data label, open the test round and download the final public configuration. It binds the collection, round, build, definition and data-label state (`label_status`); it contains no review or admin credential. Before a round opens, the file is named `playtest-draft-<round>.json` (`"label_status": "draft"`). Once opened, the data label freezes and the file downloads as `playtest-final-<round>.json` (`"label_status": "final"`).
6. Read the [public data label](data-label.md) linked from the connection page. The label freezes at first opening. Before opening, names, operator settings, destination or comment policy can still change its SHA-256. The connection page displays a **DRAFT** notice until opening and a **FINAL** notice afterward. After opening a human round, import its final configuration through the editor plugin or use the downloaded `playtest-final-<round>.json` before sharing the build. Players keep the code shown before consent and check their local export with `playtest verify-export export.json --label label.json --expect-sha256 "CODE_SHOWN_IN_GAME"`.
7. Follow [the Unity package guide](../packages/unity/README.md) or [the Godot SDK guide](../packages/godot/addons/playtest_lab/README.md). Godot requires a final configuration. The connection page identifies a disabled server-wide switch, missing browser origin allowlist entry, or paused uploads due to retention maintenance. In Unity, loading a `"draft"` configuration on a non-synthetic round logs a warning and exposes `PlaytestClient.ConfigurationWarning` (shown by the Tutorial sample before consent).
8. Complete the sample after opting in. Refresh the connection page, open its latest run, and review the round. For a separate round with people, select **Create a round for human playtesters**. Select **Store free-text comments** only if you need written feedback. That choice freezes at first opening. Set `PLAYTESTS_OPERATOR_CONTACT` before opening that round, then download the `playtest-final-<round>.json` settings and verify the published contact works.

For [Cloud studios](cloud.md), verified owners can create games within their quota. Maintainers of these projects can open human rounds after confirming the current label and player controls. [Invite players](invitations.md) after building with the final settings. [Unity WebGL](../packages/unity/README.md#webgl) and [Godot desktop](../packages/godot/README.md) use session-only queues.

On managed installations, operators configure collection for every project. A project member with the `maintainer` role (assigned by an operator in admin) can create builds and rounds, open synthetic rounds and pause collection for that project only (an operator opens and resumes human rounds); creating games, memberships and purges stay with operators. Reviewers, maintainers and operators can record and edit design decisions on a round (for example, to attach the `follow_up_build` and `follow_up_round` created later). Assigned readers, reviewers and maintainers may download the configuration of their projects; existing project-scoped permissions, retention and no-store responses still apply. The synthetic flag is immutable and exported with reports. Cohort reports stay within one round; there is no cross-round aggregate mixing synthetic and human observations.

## Definitions and compatibility

The `standard-1` adapter uses the existing v1 envelope. Build definitions are immutable JSON in `PlaytestBuild.telemetry_definition` (migration `0009`); changing a definition requires a new build. The setup screen pre-fills the latest standard definition to make that revision inexpensive.

Definitions allow up to 32 ordered checkpoint identifiers, 24 custom events, eight required properties per event (96 total per build) and 16 predefined options per enum. Properties are bounded numbers/integers, booleans or predefined identifier options. Names/options use lowercase ASCII letters, digits and underscores and begin with a letter; arbitrary strings, user code, remote schemas and unknown properties are rejected.

The server validates the fixed envelope before collection lookup, then validates checkpoints and event properties against the build definition before rate admission and again inside transactional ingestion. Imports use that same identity/definition check. Incremental summaries, replay and maintenance use the shared standard adapter, so definitions need no per-game modules or server restart.

Existing Awakening and Lane Heroes adapters, IDs, wire formats and records remain unchanged. Migration `0009` adds an empty definition to their builds and marks existing rounds as non-synthetic. Back up before applying migrations. Disabling the standard adapter for new builds does not require deleting existing data; do not reverse the migration after standard builds have been created, because that would discard their definitions.

## What the report establishes

Reports show received starts/endings, checkpoint reach including configured checkpoints with zero observations, event occurrences and distinct runs, numeric property ranges, option distributions, and median observed time between first visits to successive checkpoints in a session. Missing sequences or capture-gap markers break a timing segment; time between application sessions is never filled in. Checkpoints are not forced into a funnel and may occur out of the intended order. An outcome is an explicitly received event, not inferred from silence.

### Reading capture coverage

The panel, `playtest report` and the round download use the same counts. The JSON `summary` describes the most recent `runs` in the selection, capped at `aggregation_limit`. When `truncated` is true, `total_runs` is larger than this sample. The detailed download still lists every selected, unexpired run. `summary_unavailable` counts unavailable summaries across the selection.

Use **`observed_runs`** as the denominator for the following counts. It includes only sampled runs with current summaries. If it is zero, there is no gameplay evidence to interpret.

| Field | What it counts |
|---|---|
| `started` | Runs with a received start. |
| `finished` | Runs with an explicit ending, including partial recordings. |
| `unfinished` | Runs with no confirmed ending. Silence alone cannot establish abandonment. |
| `complete_runs` | Runs recorded from the beginning with a start, an ending and no gaps, regardless of the outcome. |
| `partial_runs` | Runs whose client declared `coverage: partial`. |
| `runs_with_gaps` | Runs with any missing sequence or capture-gap marker, counted once per run. |

These counts overlap. In [Signal Garden](walkthrough.md#3-read-observations-with-their-limits), two starts and two endings come from three runs. Only one run has full coverage. Dividing endings by starts would give a misleading completion rate.

A received event does not prove understanding, frustration or enjoyment. The local export is bounded independently of server retention. Keep its omitted count visible when interpreting it.

### Downloading round results

Anyone with review access to a `standard-1` round can download either JSON file without JavaScript.

- **Download aggregates only** saves `playtest-aggregates.json`. Its `summary` contains the same bounded counts, coverage, transitions and property distributions as an unfiltered `playtest report` on the same data. The other fields are `report_version`, `scope` (`aggregate_only`), `adapter` and `is_test`. It omits individual rows, project and round identifiers, tester IDs, filters, timestamps, comments, credentials and decision notes. Select **View all** first if you are looking at one tester.
- **Download per-run details** keeps the current filters and includes the full selection of unexpired run summaries, even beyond the aggregation limit. This private file contains tester IDs and timestamps.

Both downloads save locally. Playtest Lab sends neither to an AI service. Check sample size, declared names, rare options and numeric ranges before sharing aggregates. Even without tester IDs, a small sample may reveal how someone played.

## Developer CLI

For configuration from files, authenticated remote commands and LLM use, follow [the CLI and agent workflow](agent-workflow.md). It covers `init --manifest`, `schema`, `apply --dry-run`, collection controls, status, configuration export and reports.

Download the matching `playtest` executable from [GitHub Releases](https://github.com/dzuritaa/playtest-lab/releases). Verify its SHA-256 against `SHA256SUMS.txt` before renaming it. For a CI build, use the manifest inside the same platform artifact.

From the extracted folder, run `sha256sum -c SHA256SUMS.txt` on Linux or `shasum -a 256 -c SHA256SUMS.txt` on macOS. On Windows, run `Get-FileHash .\playtest*.exe -Algorithm SHA256` and compare the hash with the entry for that filename. On Linux and macOS, run `chmod +x playtest` after saving it as `playtest`. On Windows, save it as `playtest.exe`. Run it from its folder with `./playtest --help` or `.\playtest.exe --help`. The Linux, Windows and macOS builds include the runtime. A developer using an executable needs no Python or Django installation. macOS/Windows artifacts are not code-signed by this workflow.

```sh
playtest init --from configuration.json --dry-run
playtest init --from configuration.json
playtest doctor --json
playtest validate batch.json --config playtest.json --json
playtest validate local-export.json --json
```

PowerShell:

```powershell
.\playtest.exe init --from ".\configuration.json"
.\playtest.exe doctor --json
.\playtest.exe validate ".\local-export.json" --json
```

`init` validates and writes public configuration without overwriting files. `validate` accepts a batch or a Unity local export (also stdin with `-`), checks exact definitions and stream invariants, reports capture gaps and omitted history, and sends nothing. `doctor` validates configuration and checks `/readyz/`; if a hardened reverse proxy restricts `/readyz/` (`403`/`404`, as in `deploy/nginx.conf`), it falls back to verifying reachability and matching round IDs via `/playtests/labels/<round_id>/label.json` and reports `"scope": "configuration_and_public_label"` with `"readiness": "restricted"`. It does not authenticate or establish that a particular round is open, permitted or receiving data; confirm readiness, collection state and first receipt in the panel or with `playtest status`. `config export`, `init --from`, and `doctor` report `label_status` in JSON output and print a `DRAFT` warning or `FINAL` notice on stderr in human output when present. Older configurations without `label_status` remain valid in the CLI, `verify-export`, and Unity SDK; older SDKs ignore `label_status`, and no new field is sent on the wire.

Results go to stdout, errors to stderr; `--json` works before or after the command. Exit codes: 0 success, 1 invalid configuration/input or local file failure, 2 usage error, 3 network/readiness failure. Redirects are rejected by doctor. The original local commands accept no credentials. Authenticated remote commands use a separate project credential file; no credential is embedded in game configuration. Synthetic integration checks use their own test round.

For contributors, run `uv run python scripts/playtest.py --help`. Build a native executable with `uv run --with pyinstaller==6.17.0 python scripts/build_cli.py`; its output is under `dist/`. This is build tooling, not an installation requirement for the studio.

## Pilot acceptance

An external indie team should be able to connect its own Unity game, record a useful observation, add a custom event in a new build, and repeat a round without changing Python, Django templates or the server installation. Record time to first accepted run, steps requiring assistance, rejected events and what design decision the team actually makes. The shipped sample and automated checks establish technical behavior; they do not constitute that external pilot.
