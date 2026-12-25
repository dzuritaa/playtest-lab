# Playtest Lab for Godot 4 desktop

This project contains the Godot desktop SDK (`0.2.0`), an editor plugin, no-code scene components and two runnable examples. It uses Godot's built-in JSON, HTTPRequest and Crypto APIs. Tested on Godot 4.7.2 on Linux.

## Try the visual components (Signal relay)

1. In Playtest Lab, create a standard build with the default checkpoints `intro`, `movement` and `finish`. Open a **synthetic** round and enable uploads.
2. Open `packages/godot/project.godot` in Godot. Both the **Playtest Lab** plugin and the `PlaytestLab` autoload are already enabled. Open **Project → Tools → Playtest Lab**, then [pair the editor](addons/playtest_lab/README.md#configure-a-project-without-writing-code) or choose **Import final JSON** and confirm the round.
3. Open [components.tscn](components.tscn) and press **F6**. This scene uses only editor signal connections and the SDK components.
4. Choose **Play without sharing** and step through **Signal relay** once.
5. Choose **Signal sent / Play again**, choose **Share and play**, and press the three buttons in order (`01 Power up the relay`, `02 Rotate the antenna`, `03 Transmit the signal`). The third button records both the `finish` checkpoint and a `completed` run.
6. Wait until the top-left **Playtest** status button shows `Sent` before closing. The dashboard should show one shared run with five events (`run_started`, three checkpoints and `run_finished`). Open **Playtest** to view the deletion ID, export the local record, or stop sharing and clear.

To set up the same workflow in your own game, follow [Add scene components without writing code](addons/playtest_lab/README.md#add-scene-components-without-writing-code).

## Try the scripted example

1. Import a synthetic round or save its final JSON as `packages/godot/playtest.json`. Git ignores this file. Press **F5** in `packages/godot/project.godot`, or run `godot --path packages/godot` from the repository root. `main.gd` reuses the enabled `PlaytestLab` autoload and creates its own client if the autoload is removed.
2. Choose **Play without sharing** and reach each checkpoint. The example works offline even when no configuration is present.
3. Start again, read the data label and compare its first 16 SHA-256 characters with the code shown in the game. Choose **I agree to share this session and play**, reach each checkpoint, finish the run and keep the window open until the status reads `Uploads confirmed.`
4. Check the round in the private dashboard. Use **Show my deletion ID** or **Export my local record** before clearing the session. The exported JSON contains the tester ID, the configuration and all captured batches, including pending uploads. Keep that file private. You can check it against the canonical label with the [offline verifier](../../docs/data-label.md).

Before distributing a human build, present a clear choice in the player's language, verify the real round's final data label and deletion contact, include the matching `playtest.json` in your desktop export preset and confirm the exported application loads it. Use HTTPS. HTTP is accepted only for `localhost`, `127.0.0.1` and `[::1]` development servers.

## Install the SDK in your game

Copy [addons/playtest_lab](addons/playtest_lab) into your project's `addons` folder, or build the ZIP from this checkout by running `python scripts/build_godot_sdk.py` from the repository root and extracting `dist/playtest-godot.zip` beside your game's `project.godot`. Enable **Playtest Lab** in **Project → Project Settings → Plugins**. The ZIP includes the runtime, scene components, editor plugin, guide and license. It excludes round settings and credentials.

Read the [SDK integration guide](addons/playtest_lab/README.md) for editor pairing, scene components, custom events, exports, privacy limits and upgrading from the earlier two-file example. See [main.gd](main.gd) for a scripted control layout.

## Try a custom event

When creating a synthetic build, expand **Custom events**, enter `route_opened` as the event name, `before_first_checkpoint` as the property name and **Boolean** as the property type. Open a round and import its final configuration into the scripted example.

After opting in, choose **Show route**, hide it, reach the first checkpoint and open the route again. Finish the run and wait for confirmation. The report should show two openings in one run, one with `before_first_checkpoint` set to `true` and one with `false`. With the default checkpoints-only build or during private play, the route still works and records nothing.

## Run the integration check

From the repository root with Godot 4 on `PATH` and the Django environment installed, run:

```sh
PLAYTESTS_ADAPTER_REGISTRIES=adapters_builtin .venv/bin/python manage.py test packages.godot.test_client packages.godot.test_editor packages.godot.test_components
```

The editor test extracts the built SDK ZIP into a temporary project and checks local JSON import, cancellation, temporary editor pairing, autoload toggles, scene component insertion (including undo/redo and checkpoint-before-finish ordering) and a synthetic probe, while verifying that human rounds block probes.

The runtime test runs Django on an ephemeral loopback port with a test database and launches Godot headless against a generated synthetic configuration. It checks consent controls, checkpoints, custom events, real server receipts, stored records and offline verification against the round's label, and simulates rate limiting, malformed receipts and server-confirmed erasure. The component test runs `components.tscn` against the live local receiver and verifies that only the shared run is recorded. These tests skip when `godot` is unavailable.
