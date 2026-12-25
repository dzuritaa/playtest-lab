# Playtest Lab SDK for Godot 4 desktop

From a Playtest Lab checkout, run `python scripts/build_godot_sdk.py` to build `dist/playtest-godot.zip` and extract it beside `project.godot`, or copy `packages/godot/addons/playtest_lab` into your project's `addons` folder. Enable **Playtest Lab** (`0.2.0`) in **Project → Project Settings → Plugins**. Tested with Godot 4.7.2 on Linux.

## Configure a project without writing code

1. Create a synthetic round in Playtest Lab, open it and enable uploads. In Godot, open **Project → Tools → Playtest Lab**.
2. To use a downloaded public configuration, choose **Import final JSON**. To connect the editor directly, open the round page in Playtest Lab and choose **Connect Unity or Godot → Generate temporary token**. Verify the server URL, paste it with the project ID and temporary token into Godot, choose **Connect**, select an open round and choose **Import round**.
3. Review the destination (`res://playtest.json`), round type, server URL, label code, closing time, checkpoints and declared events. Confirm to create or replace the file, or cancel to keep the previous one. Draft configurations, closed rounds, files over 64 KiB and files containing an editor token are rejected. Restart a running game after switching rounds.
4. To use **Scene components** or share one client across scenes, choose **Add PlaytestLab autoload**. This project setting registers `PlaytestLab` and loads `res://playtest.json` on startup without opting in. It stays enabled if you disable the plugin, so choose **Remove PlaytestLab autoload** before deleting the addon. If another autoload already uses the name `PlaytestLab`, the plugin leaves it untouched. Games that create their own `PlaytestClient` in GDScript can skip this step.
5. Add `playtest.json` to your desktop export preset's non-resource file filter, then confirm the exported build loads the matching label. Before sending a build to players, import the player round's final configuration and export again.

**Send synthetic test** creates a server-side run with up to three declared checkpoints in an open, accepting synthetic round. It checks server connectivity independently of `res://playtest.json` and your game's consent or gameplay wiring, and is disabled for human or paused rounds. Check the result in the dashboard, then run your game and test both choices.

The 15-minute editor token stays in memory only. Godot clears the token field as soon as you choose **Connect**, and forgets the connection when you choose **Disconnect**, close the setup window or disable the plugin. **Revoke editor token** in the web panel invalidates it immediately. Generating a new token replaces your previous one for that project, including a connection from Unity. Never place credentials or a review link in your game.

## Add scene components without writing code

Add the **PlaytestLab** autoload under **Configuration**, import a final round and open an editable scene. The **Scene components** tab in **Project → Tools → Playtest Lab** acts on the single node selected in the Scene tree before you open the window. Undo and redo work like other scene edits. Save the scene after adding components.

1. Choose **Add consent screen** to add `PlaytestConsent` (one per scene). In the Inspector, set **Language** (`Auto`, `English` or `Español`), **Prompt On Start** and **Observation Note** (any game-specific observations in the player's language). The overlay stays hidden while editing and shows itself at runtime. It offers **Play without sharing** even when `res://playtest.json` is missing or closed. Only **Share and play** (or **Share another run**) opts in and starts a recorded run.
2. Connect **PlaytestConsent → play_requested** to your game's start action for both choices. For example, keep the first UI `Control` hidden and use the signal dialog's advanced view to connect `play_requested` to its built-in `show()` method. The overlay never pauses the scene tree or blocks gameplay input once minimized, so gate gameplay start on this signal.
3. Select the node that reports a checkpoint, reopen the plugin, choose its signal and a declared checkpoint, then choose **Add checkpoint**. The plugin pre-selects `pressed`, `body_entered` or `timeout` when available. For `body_entered` and `area_entered`, set **Actor Group** on the added `PlaytestCheckpoint` child to restrict triggers to a group such as `player` (an empty group accepts any node). Signal arguments are checked only for **Actor Group** and are never recorded or sent. Each matching signal during an active shared run records a visit.
4. Select the node that ends the run, pick its signal and outcome (`completed`, `failed` or `abandoned`), then choose **Add run finish**. If the same signal records both the final checkpoint and the ending, keep `PlaytestCheckpoint` above `PlaytestFinish` under that parent so the checkpoint records first. Triggers after the run ends are ignored until a new run starts. The SDK never infers an outcome from a scene change or exit.
5. Connect your replay button to **PlaytestConsent → prompt()**. During play, the top-left **Playtest** status button (`Playtest · …`) displays upload progress and opens controls to view the deletion ID, export the local record, or stop sharing and clear (or **Clear local record** if an upload error stopped sharing). After sharing a run, **Play without sharing** stays hidden until the player stops sharing and clears the session, so save the deletion ID or export first, then stop sharing before starting a private run.

Keep consent controls in a persistent UI or add `PlaytestConsent` with **Prompt On Start** disabled to later scenes. The `PlaytestLab` autoload keeps the session across scene changes, while the overlay belongs to its scene. To trigger components from your own connections, choose **Manual** and connect a zero-argument signal to `reach()` or `finish()`. Recheck the Inspector warnings after changing builds or signals.

## Connect your own controls

Before requesting consent, explain which actions the game records and show the data label and deletion instructions. Offer the same gameplay when players decline or when configuration loading fails.

With the `PlaytestLab` autoload enabled, read `PlaytestLab.label_url()` and `PlaytestLab.label_code()`, and leave sharing disabled if the code is empty. Call `PlaytestLab.opt_in()` only after the player agrees, then call `PlaytestLab.begin_run()` when a shared run begins. Use `PlaytestLab` in place of `lab` in the callbacks below and skip the client creation and `_ready()` steps.

## Manual integration

Without the editor plugin, keep `playtest_client.gd` and `protocol.gd` together, save the final configuration as `res://playtest.json` and keep a single client alive across scenes. If you are upgrading the earlier two-file example, update your preload paths before deleting the old root-level scripts.

```gdscript
const Client := preload("res://addons/playtest_lab/playtest_client.gd")
var lab := Client.new()

func _ready() -> void:
    add_child(lab)
    var ready_to_share := lab.load_configuration("res://playtest.json")
    # Show lab.label_url() and lab.label_code() before the player decides.
    # Leave sharing disabled when ready_to_share is false.

func player_agreed() -> void:
    if lab.opt_in():
        lab.begin_run()

func reached_intro() -> void:
    if lab.is_sharing():
        lab.checkpoint("intro")

func completed_level() -> void:
    if lab.is_sharing():
        lab.finish_run("completed")
```

Let gameplay continue regardless of sharing state or network failures. Call `begin_run()` again for each new run. Valid outcomes are `completed`, `failed` and `abandoned`. Inspect declared names with `checkpoints()`, check return values and surface `last_error` when a call fails. Give players controls to view `deletion_id()`, save their private JSON with `export_record()` (which returns the saved file path or an empty string on failure), check `pending_batches()` while uploads finish and clear local state with `stop_and_clear()`.

## Record a custom event

To record when players inspect a route, define `route_opened` under **Custom events** when creating the build, with one **Boolean** property named `before_first_checkpoint`. Explain this observation before opt-in and call the SDK only when the player opens the route.

```gdscript
func route_opened(checkpoints_reached: int) -> void:
    if lab.is_sharing():
        var properties := {"before_first_checkpoint": checkpoints_reached == 0}
        if not lab.custom_event("route_opened", properties):
            push_warning(lab.last_error)
```

- `accepts_event(name, properties)` checks the loaded definition without requiring consent or recording anything. Use it to decide which observations to explain before opt-in.
- `custom_event(name, properties)` requires active sharing and an active run. Accepted calls queue a snapshot for upload. Rejected calls return `false` without consuming a sequence number. For a declared event with no properties, call `lab.custom_event("hint_opened")`.
- Pass the exact declared fields using `String` keys, booleans, finite numbers within inclusive bounds, whole numbers for integers and exact `String` choices for enums. Free text and nested structures are rejected. To change the definition, create a new build and import its final configuration.

## Limits and privacy

- Desktop builds only (`OS.has_feature("pc")`). The client sends run starts, declared checkpoints and custom events, and run finishes. It never sends comments, counts background time separately and records paused scene-tree time as excluded time.
- Opting in creates one random tester ID for that round and session. Each subsequent run in the same session receives fresh run and session IDs. Restarting the game or clearing the session creates a new tester ID on the next opt-in. Players should save each ID for deletion requests. The host receives standard network metadata.
- The client holds up to 1,024 observations in memory per session, including delivered events. When full it ends the active run and stops recording while keeping the history available for export. It clears the session after seven days at the latest. Closing the game loses pending observations because no automatic disk journal is written.
- `stop_and_clear()` cancels the active request and clears local memory, though an in-flight request may already have reached the server. Earlier uploads and saved exports remain. Players use the deletion contact on the data label to request removal of uploaded records.
- The sender freezes each attempted batch of up to 16 events and retries transport failures, HTTP 408, 429 and 5xx responses with backoff. Other failures, including an invalid receipt, stop sharing while keeping the local record available for inspection or export. An explicit HTTP 410 `tester_erased` response clears the local session. Redirects are disabled.
- The client requires HTTPS (HTTP is accepted only for `localhost`, `127.0.0.1` and `[::1]`) and accepts only a final `standard-1` configuration with a UTC closing time. It refuses new runs after `closes_at` according to the local clock, while the server controls admission of late uploads.
