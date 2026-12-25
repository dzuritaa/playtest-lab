# Playtest Lab for Unity

An MIT-licensed client for the Playtest Lab `standard-1` adapter. Your Unity project uses Inspector actions or C# with exported JSON settings; it does not need Python, Django, a custom server adapter, or read credentials.

Use **Unity 6** on desktop or [WebGL](#webgl). Desktop builds retain a local journal. WebGL keeps a record for the current session only. Mobile lifecycle handling is unsupported.

## Install and connect

1. [Start a local workspace](../../README.md#start-here) or sign in to your team's server. Choose **Prepare Unity test**, open the synthetic round and download its final JSON.
2. In Unity 6, open **Package Manager → Install package from disk** and choose this folder's `package.json`. Under **Samples**, import **Tutorial playtest** and open `TutorialPlaytest.unity`.
3. Press **Play → Choose Playtest Lab JSON** and select the download. This Editor shortcut accepts only final synthetic tutorial settings and lasts for the current session. To keep the configuration or make a build, stop Play and use **Tools → Playtest Lab → Import final JSON instead**. Save the scene.
4. Choose **Share this playtest**, complete the three steps and wait for **Pending observations** to reach zero. Open the round report and check for `intro`, `movement`, `finish` and a confirmed ending. Choosing **Play without sharing** lets you play without uploading.

On desktop use loopback HTTP only for development on the same computer. If required, allow HTTP in development builds in Player Settings. Use HTTPS for remote servers.

The published [beta 3 package](https://github.com/dzuritaa/playtest-lab/tree/v0.10.0-beta.3/packages/unity) uses manual TextAsset assignment. Use the package from this checkout for the Editor window, WebGL, file picker and Inspector actions.

## Set up your own scene

1. In the panel, open a round and choose **Connect Unity or Godot → Generate temporary token**. In Unity open your scene, then **Tools → Playtest Lab**. Check the server URL, enter it with the project ID and temporary token, and choose **Connect**. The token lasts 15 minutes. Unity keeps it in memory. **Disconnect** forgets it locally. **Revoke editor token** in the panel revokes it.
2. Select the round by build and name. **Send synthetic test** adds a simulated run to an open synthetic round. The server checks the destination and returns the accepted observation count. This checks the connection to the server. To test your actual game wiring, complete a run in Play mode and check the panel.
3. Choose **Import into scene**. Alternatively, choose **Import final JSON instead** with the public file downloaded from the panel. Neither path needs a token in your build. Unity writes only public settings under `Assets/PlaytestLab`, assigns them to the scene's Playtest Client and adds Playtest Actions. Reimporting changes the active scene's assignment. Save the scene.
4. Choose **Add consent screen** for the built-in player controls. The player can inspect the data label, share and begin a run, or play without sharing. Reopen the small status button to export, view the deletion ID or stop sharing. The screen leaves gameplay running. Use it on a start screen so players can decide before the first checkpoint. The tutorial already has its own controls.
5. Select a scene object and a declared checkpoint in the window. Choose **Add checkpoint to selection**. Bind **Playtest Checkpoint → Reach()** to the object's UnityEvent, or check **On Enable** for an object activated when players reach that point. Every activation during a shared run records another visit. Use **Playtest Actions → CompleteRun()** at the end and **StartNextRun()** for replay. Save the scene again.
6. Press **Play**. The window shows sharing status, pending uploads and any SDK errors. Confirm the expected checkpoints and ending on the selected round's report before inviting players.

## WebGL

- Serve the game **and** Playtest Lab over HTTPS. Set the exact game origin (for example `https://game.example.org`, without a path or trailing slash) on the round before opening it. The operator must include this origin in `PLAYTESTS_ALLOWED_ORIGINS`. Use the origin hosting the Unity page, including its port if nonstandard. Allow the API origin in the game's `connect-src` policy if configured. Test the deployed page because Play mode uses the desktop client.
- Before consent the SDK creates no tester ID and sends no observations. On opt-in it holds an ID, queue and history in memory. No SDK journal, lock file or browser storage is used. The same event caps, receipt checks and retry rules apply while the client is alive. Wait for zero pending observations before leaving. Reloading, closing the tab or destroying the client discards pending uploads, the record and the deletion ID. A new session requires consent and gets a new ID.
- Offer **Export my local record** and **Show my deletion ID** before clearing or leaving. `ExportRecord()` requests a JSON browser download from a player action. `ExportLocal(path)` ignores the path on WebGL. A success result means the download was requested. Check the browser's download list. Embedded pages may need download permission. Saved files and previous uploads survive local clearing.
- A failed CORS preflight may appear as a deferred network error. Confirm the two HTTPS URLs, the round origin, the server allowlist and the browser's network panel. Never publish player payloads.

## Connect buttons without writing C#

Add **Playtest Actions** to one active GameObject in your scene. Unity adds **Playtest Client** automatically. Drag the final JSON from Assets into **Configuration**. In each button's **On Click ()** or another UnityEvent, add the GameObject and choose the corresponding Playtest Actions method.

| Player action | Inspector method |
|---|---|
| Explicitly opt in and start | `ShareAndStart()` |
| Reach a checkpoint | `Checkpoint(string)` with the exact declared name |
| Complete the run | `CompleteRun()` |
| Play again while sharing | `StartNextRun()` |
| Export or view the deletion ID on request | `ExportRecord()` or `ShowDeletionId()` |
| Dismiss the displayed message | `HideMessage()` |
| Decline or stop and clear local records | `StopSharingAndClear()` |

Wire **Message** to a private UI label's dynamic string setter. It can contain a local file path or deletion ID. Never log it. Explain the data label and clearing behavior before consent, allow play without sharing and offer export and ID access before clearing. Keep the GameObject active until uploads finish. These bindings suit single-scene games with existing UI events. Use the API below for custom events, other outcomes or detailed upload status.

## Instrument your own game

Use the built-in consent screen or show your own explanation before enabling collection. The sample contains a working explanation and controls you can adapt.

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

`BeginRun` creates a new run and session; reopening the application starts a new run instead of inventing continuity with a closed application. The round-scoped tester identifier persists locally on desktop and in memory on WebGL. Call `SetGameplayPaused(true)` when your game pauses: foreground time is simulation time, application background time is separate, and explicit game pauses are excluded time. No planning time is inferred.

## Desktop storage, retries and stopping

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

Add `"testables": ["gg.gametimecontinuum.playtest-lab"]` to the host project's `Packages/manifest.json` and install Unity Test Framework. Run **EditMode** in an empty scene for configuration import and checkpoint setup. Run **PlayMode** for schema-bound properties, configuration, consent, checkpoint activation, retry after restart, HTTP 410 handling, offline exports, retention, storage failures and round isolation.

Set `PLAYTEST_LAB_TEST_OUTPUT` to a temporary directory when running Unity tests to export C#-generated configuration, batch and local-history fixtures for cross-validation with the server and CLI. See the repository's standard telemetry guide.

## Data label at consent

`PlaytestClient.LabelSha256` exposes the optional full label hash before consent; `LabelUrl` points to the round's public page. The tutorial displays its grouped short fingerprint and URL when present. `ExportLocal` retains the full hash and optional `label_status` in its configuration. Players can run `playtest verify-export export.json --label label.json`; see [the format and honest limits](../../docs/data-label.md). This only checks the player's own Playtest Lab record, not other game code or the host's storage and deletion.

### Draft vs final configurations

Exported configurations include an optional `label_status` (`"draft"` before the round first opens, `"final"` once the data label is frozen). Older configurations without `label_status` remain valid, and nothing about `label_status` is sent on the wire.

If a non-synthetic (human) round is configured with a `"draft"` file, `PlaytestClient.Configure` logs a warning and exposes `PlaytestClient.ConfigurationWarning`, which the **Tutorial playtest** sample surfaces in its UI before consent. After opening a human round, download the `playtest-final-<round>.json` file and replace the draft in Unity before distributing the build.
