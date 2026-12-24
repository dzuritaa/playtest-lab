# Playtest Lab for Godot 4 desktop

This project includes a runnable checkpoint walkthrough and two GDScript files for your game. It uses Godot’s built-in JSON, HTTPRequest and Crypto APIs. Tested on Godot 4.7.2 on Linux.

## Try the example

1. In Playtest Lab, create a standard build with the default checkpoints `intro`, `movement` and `finish`. Open a **synthetic** round and enable uploads.
2. Download the **final** configuration from the connection page. Save it as `packages/godot/playtest.json`. The project ignores that file in Git. Use the downloaded file unchanged. Never include a password, API token or review link.
3. Open `packages/godot/project.godot` in Godot and press F5. From the repository root you can also run `godot --path packages/godot`.
4. Choose **Play without sharing** and reach each checkpoint. The example works offline even when no configuration is present.
5. Start again and read the data label. Compare its first 16 hash characters with the code in the game. Choose **I agree to share this session and play**. Reach each checkpoint, finish the run and leave the window open until the uploads are confirmed.
6. Check the round in the private dashboard. Use **Show my deletion ID** or **Export my local record** before clearing the session. The exported JSON includes the tester ID, the configuration and all captured batches, including pending uploads. Keep that file private. You can verify it against the canonical label with the [offline verifier](../../docs/data-label.md).

Before distributing a human build, provide a clear choice in the player’s language, verify the real round’s final data label and deletion contact, and include the matching `playtest.json` in your export preset. Confirm the exported desktop application can load the file. Use HTTPS. HTTP is accepted only for `localhost`, `127.0.0.1` and `[::1]` development servers.

## Integrate in a game

Copy `protocol.gd` and `playtest_client.gd` into your project root. If you move them, adjust the preload path. Keep one client alive across scenes for the session.

```gdscript
const Client := preload("res://playtest_client.gd")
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

Let gameplay continue regardless of sharing or network failures. Call `begin_run()` again for each new run. The other outcomes are `failed` and `abandoned`. Use `checkpoints()` to inspect the allowed names. Check the return values and show `last_error` if an operation fails. The example in [main.gd](main.gd) demonstrates the controls for viewing the ID, exporting and stopping.

## Limits and privacy

- This desktop client emits run starts, declared checkpoints and run finishes. It validates custom event definitions in the configuration but does not send custom events, free text or comments. It counts background time separately and treats a paused scene tree as excluded time.
- Opting in creates a random tester ID for this round and session. Subsequent runs have fresh run and session IDs. Restarting or clearing creates a new tester ID on the next opt-in. Save each ID for deletion requests. The host receives normal network metadata.
- The client holds at most 1,024 observations in memory per session, including delivered events. When full it stops recording. It clears the session after seven days at the latest. Closing the game loses pending observations. No automatic disk journal is created.
- `stop_and_clear()` cancels the active request and clears the local session. A request may already have reached the server. Previously uploaded records and separately saved exports remain. Use the deletion contact on the label to request removal of uploads.
- The sender freezes each attempted batch of up to 16 events. It retries transport failures, HTTP 408, 429 and server errors with backoff. Other failures, including a bad receipt, stop sharing while preserving the record for inspection. An explicit `tester_erased` response clears the session. Redirects are disabled.
- The client accepts the server’s final standard-1 configuration with UTC closing time. It refuses new runs after the scheduled close according to the local clock. The server controls admission of late uploads.

## Run the integration check

From the repository root with Godot 4 on PATH and the Django environment installed, run

```sh
PLAYTESTS_ADAPTER_REGISTRIES=adapters_builtin .venv/bin/python manage.py test packages.godot.test_client
```

The test starts Django on an ephemeral loopback port using a test database. Godot runs headless with a generated synthetic configuration. It exercises the consent controls, delivers a five-event run to the receiver and exports it to temporary storage. The test checks the real receipt, stored records and offline verification against the round’s label. Rate limiting, malformed receipts and server-confirmed erasure use simulated responses. The test skips when Godot is unavailable.
