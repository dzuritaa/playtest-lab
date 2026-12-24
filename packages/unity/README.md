# Playtest Lab for Unity

An MIT-licensed client for the Playtest Lab `standard-1` adapter. Your Unity project uses C# and exported JSON settings; it does not need Python, Django, a custom server adapter, or read credentials.

This first package targets **Unity 6 desktop builds**. WebGL persistence and mobile lifecycle handling are not supported yet. The server protocol remains HTTP/JSON and accepts other clients.

## Install and connect

1. In Package Manager, select **Install package from disk** and choose this directory's `package.json`. For SDK `0.1.3`, use the local package while testing the candidate. Once the beta 3 tag is available, the Git dependency is `https://github.com/dzuritaa/playtest-lab.git?path=/packages/unity#v0.10.0-beta.3`.
2. In the server panel, create a game, configure a standard build and keep the default **synthetic test round** with comment storage off. The example uses the `intro`, `movement`, `finish` checkpoints.
3. Download the client configuration (`playtest-draft-<round>.json` before opening, or `playtest-final-<round>.json` once opened). Import the JSON into your Unity project's Assets directory as a TextAsset.
4. Import the **Tutorial playtest** sample from Package Manager and open `TutorialPlaytest.unity`. Select its tutorial GameObject and assign the JSON to the client's **Configuration** field. To use the script in another scene, add `TutorialPlaytest` to a GameObject; its required `PlaytestClient` component is added automatically.
5. Open the round and enable uploads in the panel. Server-wide collection must also be enabled by the operator. For human rounds, download the `playtest-final-<round>.json` configuration after opening and replace any earlier draft before sharing the build.
6. Enter Play mode, choose whether to share, and complete the steps. Check the connection page for the first receipt, then open the round report.

For local HTTP development, use `http://127.0.0.1:<port>` and allow HTTP in Unity's development Player settings if required. Remote servers must use HTTPS. The packaged sample works without telemetry when the player declines.

## Instrument your own game

Show your own consent explanation before enabling collection. The sample contains a working explanation and controls you can adapt.

```csharp
client.SetConsent(true); // Only after an explicit player action.
client.BeginRun();
client.Checkpoint("intro");
client.Track("level_finished",
    TelemetryProperty.Option("level", "one"),
    TelemetryProperty.Boolean("won", true));
client.FinishRun("completed");
```

Declare `level_finished` and its required properties in the panel before sending it: `level` is an enum with option `one`, and `won` is a boolean. Calls return false and set `LastError` when a definition does not match. Numeric properties use `Number` or `Integer` and must respect their declared bounds. Free text is not a custom property type.

`BeginRun` creates a new run and session; reopening the application starts a new run instead of inventing continuity with a closed application. The round-scoped tester identifier persists locally. Call `SetGameplayPaused(true)` when your game pauses: foreground time is simulation time, application background time is separate, and explicit game pauses are excluded time. No planning time is inferred.

## Storage, retries and stopping

- No data is sent or recorded before consent. Declining or calling `SetConsent(false)` aborts uploads and clears the local queue and history for that round. Check its return value and `LastError` if storage access prevents clearing.
- A single active client and an exclusive per-round storage lock prevent concurrent writers. Storage errors stop capture; existing records are preserved for recovery.
- Queued batches are immutable once sent and remain identical after restart. Receipts must match the batch before the queue is cleared. Network failures, 408, 429 and 5xx retry with bounded backoff and `Retry-After` handling. Oversized batches split on 413 with new batch IDs and unchanged event IDs. Other rejections stop sending for inspection. A `410 tester_erased` response stops collection and attempts to erase local data. All other 410 responses, including `collection_closed`, `run_expired` and unrecognized or empty bodies, stop uploads and preserve the record. If cleanup fails, show `LastError` and offer another attempt with `SetConsent(false)`.
- The SDK caps pending observations at 512, events at 2 KiB, local history at 1024 observations, and the journal at 8 MiB. The SDK removes events older than seven days when it opens the journal for local access or collection. Expiration leaves the deletion ID available. A full queue drops observations and emits a capture-gap marker before subsequent capture where possible; an unreceived ending stays unknown.
- Files are stored below `Application.persistentDataPath`, named by round UUID. The local history retains acknowledged observations up to its cap, so players can export after upload. Omitted history is disclosed as `history_omitted`.
- `client.ExportLocal(newFilePath)` writes a new JSON file and never overwrites an existing file. The export includes public configuration and local identifiers/events. It is a player-controlled export; clearing SDK storage does not delete files the player exported separately.

### Access while sharing is off

Keep **Export my local record** and **Show my deletion ID** available before the consent decision and after uploads stop. On restart, load the same round configuration. Call `ExportLocal` or `GetDeletionId` only when the player asks. Both use the existing round's journal without creating a tester ID, resuming the queue or making network requests. Only explicit consent can start uploads.

If the record is missing, empty, expired, locked or damaged, show `LastError` and let the player retry. An empty or expired history has no events to export. A retained ID or a previous export may still be available. Offer these actions before declining or clearing local records.

Validate an export offline and compare it with the final label from the round's public page.

```sh
playtest validate local-export.json --json
playtest verify-export local-export.json --label label.json
```

## Requesting server deletion

Stopping sharing clears the queue and local history. An operator handles earlier uploads. The tutorial lets players reveal the previous ID before declining, or after stopping until they dismiss it or close the sample. Send only the `tester_id` privately to the operator listed on the label. Never post it in an issue or send the full export.

For a custom UI, call `client.GetDeletionId()` before `SetConsent(false)`. It returns the same ID as the export or null if unavailable. On explicit player request it can read an existing local record after restart without enabling uploads. Keep the ID hidden until requested, offer a way to dismiss it, and never log or persist a second copy. After clearing the journal, the SDK cannot recover the ID. A player can still use an earlier export.

## Tests

Add `"testables": ["gg.gametimecontinuum.playtest-lab"]` to the host project's `Packages/manifest.json` and install Unity Test Framework. Run the package's **PlayMode** tests. They cover schema-bound properties, configuration, consent, retry after restart, HTTP 410 handling, offline exports, retention, storage failures and round isolation.

Set `PLAYTEST_LAB_TEST_OUTPUT` to a temporary directory when running Unity tests to export C#-generated configuration, batch and local-history fixtures for cross-validation with the server and CLI. See the repository's standard telemetry guide.

## Data label at consent

`PlaytestClient.LabelSha256` exposes the optional full label hash before consent; `LabelUrl` points to the round's public page. The tutorial displays its grouped short fingerprint and URL when present. `ExportLocal` retains the full hash and optional `label_status` in its configuration. Players can run `playtest verify-export export.json --label label.json`; see [the format and honest limits](../../docs/data-label.md). This only checks the player's own Playtest Lab record, not other game code or the host's storage and deletion.

### Draft vs final configurations

Exported configurations include an optional `label_status` (`"draft"` before the round first opens, `"final"` once the data label is frozen). Older configurations without `label_status` remain valid, and nothing about `label_status` is sent on the wire.

If a non-synthetic (human) round is configured with a `"draft"` file, `PlaytestClient.Configure` logs a warning and exposes `PlaytestClient.ConfigurationWarning`, which the **Tutorial playtest** sample surfaces in its UI before consent. After opening a human round, download the `playtest-final-<round>.json` file and replace the draft in Unity before distributing the build.
