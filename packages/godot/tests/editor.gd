@tool
extends EditorPlugin
## Loaded only as a second plugin in the integration test's temporary project.

func _enter_tree() -> void:
    _check.call_deferred()


func _check() -> void:
    while EditorInterface.get_resource_filesystem().is_scanning():
        await get_tree().process_frame
    for plugin in get_tree().root.find_children("*", "EditorPlugin", true, false):
        if plugin.get_script() and plugin.get_script().resource_path == "res://addons/playtest_lab/plugin.gd":
            await _exercise(plugin)
            get_tree().quit()
            return
    get_tree().quit(1)


func _exercise(plugin) -> void:
    plugin._open()
    assert(plugin.window.visible and plugin.token.secret)
    plugin._choose_file("res://source.json")
    assert(plugin.review.visible and not FileAccess.file_exists(plugin.CONFIG))
    plugin.review.get_ok_button().pressed.emit()
    var config: Dictionary = plugin.Protocol.read_config(plugin.CONFIG)
    assert(config.is_test and config == plugin.Protocol.read_config("res://source.json"))
    var original := FileAccess.get_file_as_bytes(plugin.CONFIG)
    for change in [{"label_status": "draft"}, {"token": "secret"}, {"closes_at": "2000-01-01T00:00:00Z"}]:
        plugin._preview(config.merged(change, true))
        assert(plugin.pending.is_empty() and not plugin.review.visible)
    var args := OS.get_cmdline_user_args()
    plugin.server.text = args[0]
    plugin.project.text = args[1]
    plugin.token.text = OS.get_environment("PLAYTEST_EDITOR_TOKEN")
    plugin._connect_project()
    assert(not plugin.token.has_undo())
    var conn = plugin.connection
    while conn.busy:
        await get_tree().process_frame
    assert(plugin.token.text.is_empty() and conn.connected and plugin.rounds.item_count == 2)
    plugin.refresh_button.pressed.emit()
    while conn.busy:
        await get_tree().process_frame

    for index in 2:
        var item: Dictionary = conn.rounds[index]
        assert(item.accepts_collection and item.round_id == (args[2] if item.is_test else args[3]))
        plugin.rounds.select(index)
        plugin.rounds.item_selected.emit(index)
        assert(plugin.probe_button.disabled == (not item.is_test))
        if item.is_test:
            plugin.probe_button.pressed.emit()
            while conn.busy:
                await get_tree().process_frame
        else:
            conn.send_probe(index)
            assert(not conn.busy and conn.connected)
        plugin.import_button.pressed.emit()
        while conn.busy:
            await get_tree().process_frame
        assert(plugin.review.visible and plugin.pending.round_id == item.round_id)
        if item.is_test:
            assert(plugin.pending == config)
        plugin.review.get_cancel_button().pressed.emit()
        assert(plugin.pending.is_empty() and FileAccess.get_file_as_bytes(plugin.CONFIG) == original)

    # Replacing the local round requires an explicit confirmation.
    conn.fetch_configuration(0 if not conn.rounds[0].is_test else 1)
    while conn.busy:
        await get_tree().process_frame
    assert(plugin.review.visible and "Human" in plugin.review_details.text)
    plugin.review.get_ok_button().pressed.emit()
    assert(not plugin.Protocol.read_config(plugin.CONFIG).is_test)

    plugin.autoload_button.pressed.emit()
    assert(plugin._autoload_path() == "*" + plugin.AUTOLOAD and not plugin.autoload_button.disabled)
    await _scene_tools(plugin)
    plugin.autoload_button.pressed.emit()
    assert(not ProjectSettings.has_setting("autoload/PlaytestLab"))
    ProjectSettings.set_setting("autoload/PlaytestLab", "*res://other.gd")
    plugin._toggle_autoload()
    assert(plugin.autoload_button.disabled and plugin._autoload_path() == "*res://other.gd")
    ProjectSettings.clear("autoload/PlaytestLab")
    plugin.token.text = "forget me"
    plugin.window.hide()
    assert(plugin.token.text.is_empty() and not plugin.connection.connected)
    conn.refresh_rounds()
    assert(not conn.busy and not conn.connected and conn.rounds.is_empty())
    print("GODOT EDITOR PASS")


func _scene_tools(plugin) -> void:
    plugin.window.hide()
    var level := Node.new()
    level.name = "TestLevel"
    EditorInterface.add_root_node(level)
    var button := Button.new()
    button.name = "Gate"
    level.add_child(button)
    button.owner = level
    await get_tree().process_frame
    var selection := EditorInterface.get_selection()
    selection.clear()
    plugin._open()
    plugin.tabs.current_tab = 1
    assert(not plugin.window.exclusive)
    assert(plugin.scene_checkpoint.disabled)
    selection.add_node(button)
    await get_tree().process_frame
    assert(not plugin.scene_consent.disabled and not plugin.scene_checkpoint.disabled)
    assert(plugin.trigger.get_item_text(plugin.trigger.selected) == "pressed")
    plugin.scene_consent.pressed.emit()
    plugin.scene_consent.pressed.emit()
    assert(level.get_child_count() == 2)
    plugin.outcome.select(1)
    plugin.scene_finish.pressed.emit()
    assert(button.get_child_count() == 1)
    plugin.checkpoint.select(1)
    plugin.scene_checkpoint.pressed.emit()
    plugin.scene_checkpoint.pressed.emit()
    assert(button.get_child_count() == 2)
    var undo = plugin.get_undo_redo()
    var history = undo.get_history_undo_redo(undo.get_object_history_id(level))
    assert(history.undo() and button.get_child_count() == 1)
    assert(history.redo() and button.get_child_count() == 2)
    plugin.window.hide()
    var packed := PackedScene.new()
    assert(packed.pack(level) == OK)
    assert(ResourceSaver.save(packed, "res://test_level.tscn") == OK)
    var saved := (load("res://test_level.tscn") as PackedScene).instantiate()
    assert(saved.get_node("PlaytestConsent").scene_file_path == plugin.Consent.resource_path)
    var point := saved.get_node("Gate/PlaytestCheckpoint")
    assert(point.get_index() == 0)
    assert(point.checkpoint_name == "movement" and point.trigger_signal == "pressed")
    assert(saved.get_node("Gate/PlaytestFinish").outcome == "failed")
    saved.free()
    plugin._open()
