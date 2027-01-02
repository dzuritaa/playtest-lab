@tool
extends EditorPlugin

const Protocol := preload("protocol.gd")
const Connection := preload("editor_connection.gd")
const Consent := preload("consent.tscn")
const Checkpoint := preload("checkpoint.gd")
const Finish := preload("finish.gd")
const MENU := "Playtest Lab"
const CONFIG := "res://playtest.json"
const AUTOLOAD := "res://addons/playtest_lab/autoload.gd"

var window := Window.new()
var picker := EditorFileDialog.new()
var review := ConfirmationDialog.new()
var connection := Connection.new()
var server := LineEdit.new()
var project := LineEdit.new()
var token := LineEdit.new()
var login := VBoxContainer.new()
var remote := VBoxContainer.new()
var rounds := OptionButton.new()
var refresh_button: Button
var import_button: Button
var probe_button: Button
var local_button: Button
var autoload_button: Button
var destination: Label
var review_details: Label
var status: Label
var installed: Label
var pending := {}
var tabs := TabContainer.new()
var scene_status: Label
var scene_consent: Button
var scene_checkpoint: Button
var scene_finish: Button
var trigger := OptionButton.new()
var checkpoint := OptionButton.new()
var outcome := OptionButton.new()


func _enter_tree() -> void:
    add_tool_menu_item(MENU, _open)
    add_child(connection)
    connection.updated.connect(_update_connection)
    connection.configuration_received.connect(_preview)
    EditorInterface.get_base_control().add_child(window)
    window.title = MENU
    window.visible = false
    window.exclusive = false
    window.transient = true
    window.close_requested.connect(window.hide)
    window.visibility_changed.connect(_on_visibility_changed)

    var scale := EditorInterface.get_editor_scale()
    var margin := MarginContainer.new()
    margin.set_anchors_preset(Control.PRESET_FULL_RECT)
    for side in ["margin_left", "margin_right", "margin_top", "margin_bottom"]:
        margin.add_theme_constant_override(side, int(10 * scale))
    window.add_child(margin)

    var layout := VBoxContainer.new()
    layout.add_theme_constant_override("separation", int(8 * scale))
    margin.add_child(layout)
    tabs.size_flags_vertical = Control.SIZE_EXPAND_FILL
    tabs.size_flags_horizontal = Control.SIZE_EXPAND_FILL
    layout.add_child(tabs)

    var close_bar := HBoxContainer.new()
    close_bar.alignment = BoxContainer.ALIGNMENT_END
    layout.add_child(close_bar)
    var close_button := Button.new()
    close_button.text = "Close"
    close_button.pressed.connect(window.hide)
    close_bar.add_child(close_button)

    var panel := _tab("Configuration")
    _label(panel, "Project configuration", true)
    installed = _label(panel)
    local_button = _button(panel, "Import final JSON…", func(): picker.popup_centered_ratio(0.7))
    panel.add_child(HSeparator.new())
    _label(panel, "Connect to Playtest Lab", true)
    panel.add_child(login)
    _label(login, "Check the server address before entering your 15-minute editor token.")
    var form := GridContainer.new()
    form.columns = 2
    login.add_child(form)
    _field(form, "Server URL", server, "https://lab.example.org")
    _field(form, "Project ID", project, "Project UUID")
    _field(form, "Temporary token", token, "ptl_…")
    token.secret = true
    _button(login, "Connect", _connect_project)

    panel.add_child(remote)
    destination = _label(remote)
    rounds.fit_to_longest_item = false
    rounds.clip_text = true
    rounds.item_selected.connect(_select_round)
    remote.add_child(rounds)
    var actions := HBoxContainer.new()
    remote.add_child(actions)
    refresh_button = _button(actions, "Refresh", connection.refresh_rounds)
    import_button = _button(actions, "Import round…", func(): connection.fetch_configuration(rounds.selected))
    probe_button = _button(actions, "Send synthetic test", func(): connection.send_probe(rounds.selected))
    probe_button.tooltip_text = "Create a synthetic run on the server without playing the game."
    _button(remote, "Disconnect", connection.disconnect_project)
    status = _label(panel)

    panel.add_child(HSeparator.new())
    _label(panel, "Desktop client", true)
    _label(panel, "Optional for games without a client. The autoload reads playtest.json across scenes. Sharing starts off.")
    autoload_button = _button(panel, "", _toggle_autoload)
    _label(panel, "Include playtest.json in your export preset. Test your consent controls in the exported game.")

    var scene := _tab("Scene components")
    _label(scene, "Player controls", true)
    _label(scene, "Add one consent screen to the scene. Connect its play_requested signal to start gameplay after either choice.")
    scene_consent = _button(scene, "Add consent screen", _insert.bind(Consent))
    scene.add_child(HSeparator.new())
    _label(scene, "Selected node", true)
    scene_status = _label(scene)
    _label(scene, "Record when the parent emits this signal. Choose Manual to connect reach() or finish() yourself.")
    scene.add_child(trigger)
    _label(scene, "Checkpoint", true)
    scene.add_child(checkpoint)
    scene_checkpoint = _button(scene, "Add checkpoint", _insert.bind(Checkpoint))
    _label(scene, "Run outcome", true)
    for value in ["completed", "failed", "abandoned"]:
        outcome.add_item(value)
    scene.add_child(outcome)
    scene_finish = _button(scene, "Add run finish", _insert.bind(Finish))
    _label(scene, "Save the scene after adding components. Edit their settings in the Inspector.")
    for options in [trigger, checkpoint, outcome]:
        options.fit_to_longest_item = false
        options.clip_text = true

    window.add_child(picker)
    picker.title = "Import final Playtest Lab configuration"
    picker.file_mode = FileDialog.FILE_MODE_OPEN_FILE
    picker.access = FileDialog.ACCESS_FILESYSTEM
    picker.filters = PackedStringArray(["*.json ; Playtest Lab configuration"])
    picker.file_selected.connect(_choose_file)
    window.add_child(review)
    review.title = "Confirm project configuration"
    var details := ScrollContainer.new()
    details.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
    review.add_child(details)
    review_details = _label(details)
    review_details.size_flags_horizontal = Control.SIZE_EXPAND_FILL
    review.confirmed.connect(_install)
    review.canceled.connect(func(): pending = {})

    EditorInterface.get_selection().selection_changed.connect(_on_selection_changed)
    scene_changed.connect(_on_scene_changed)


func _tab(title: String) -> VBoxContainer:
    var scroll := ScrollContainer.new()
    scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
    scroll.name = title
    tabs.add_child(scroll)
    var panel := VBoxContainer.new()
    panel.size_flags_horizontal = Control.SIZE_EXPAND_FILL
    panel.add_theme_constant_override("separation", int(9 * EditorInterface.get_editor_scale()))
    scroll.add_child(panel)
    return panel


func _exit_tree() -> void:
    var editor_selection := EditorInterface.get_selection()
    if editor_selection and editor_selection.selection_changed.is_connected(_on_selection_changed):
        editor_selection.selection_changed.disconnect(_on_selection_changed)
    if scene_changed.is_connected(_on_scene_changed):
        scene_changed.disconnect(_on_scene_changed)
    remove_tool_menu_item(MENU)
    connection.disconnect_project()
    window.queue_free()


func _on_selection_changed() -> void:
    if window.visible:
        _update_scene(Protocol.read_config(CONFIG))


func _on_scene_changed(_scene_root: Node) -> void:
    if window.visible:
        _update_scene(Protocol.read_config(CONFIG))


func _label(parent: Control, text := "", heading := false) -> Label:
    var label := Label.new()
    label.text = text
    label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
    if heading:
        label.add_theme_font_override("font", EditorInterface.get_editor_theme().get_font("bold", "EditorFonts"))
    parent.add_child(label)
    return label


func _field(form: GridContainer, title: String, field: LineEdit, hint: String) -> void:
    _label(form, title).autowrap_mode = TextServer.AUTOWRAP_OFF
    field.placeholder_text = hint
    field.size_flags_horizontal = Control.SIZE_EXPAND_FILL
    form.add_child(field)


func _button(parent: Control, title: String, action: Callable) -> Button:
    var button := Button.new()
    button.text = title
    button.size_flags_horizontal = Control.SIZE_EXPAND_FILL
    button.pressed.connect(action)
    parent.add_child(button)
    return button


func _open() -> void:
    _update_project()
    _update_connection()
    if window.visible:
        window.grab_focus()
        return
    window.popup_centered_clamped(Vector2i(Vector2(580, 630) * EditorInterface.get_editor_scale()), 0.9)


func _on_visibility_changed() -> void:
    if not window.visible:
        pending = {}
        token.text = ""
        connection.disconnect_project()


func _connect_project() -> void:
    var secret := token.text
    token.text = ""
    connection.connect_project(server.text, project.text, secret)


func _update_connection() -> void:
    status.text = connection.message
    login.visible = not connection.connected and not connection.busy
    remote.visible = not login.visible
    if remote.visible:
        destination.text = server.text.strip_edges() + " · " + project.text.strip_edges()
    local_button.disabled = connection.busy
    refresh_button.disabled = connection.busy
    rounds.disabled = connection.busy or connection.rounds.is_empty()
    var previous := rounds.get_selected_metadata()
    rounds.clear()
    for item in connection.rounds:
        var prefix := "Synthetic" if item.is_test else "Human"
        if not item.accepts_collection:
            prefix += " (unavailable)"
        rounds.add_item(prefix + " · " + item.round_id.left(8) + " · " + item.name)
        var index := rounds.item_count - 1
        rounds.set_item_metadata(index, item.round_id)
        if previous == item.round_id:
            rounds.select(index)
    _select_round(rounds.selected)


func _select_round(index: int) -> void:
    import_button.disabled = connection.busy or index < 0
    probe_button.disabled = import_button.disabled or not connection.rounds[index].is_test or not connection.rounds[index].accepts_collection


func _summary(config: Dictionary) -> String:
    var kind := "Synthetic" if config.is_test else "Human"
    var events := PackedStringArray()
    for event in config.definition.events:
        events.append(event.name)
    return "%s round · %s\n%s\nLabel %s · Closes %s\nCheckpoints: %s\nEvents: %s" % [
        kind, config.server_url, config.round_id, config.label_sha256.left(16), config.closes_at,
        ", ".join(config.definition.checkpoints) if config.definition.checkpoints else "none",
        ", ".join(events) if events else "none"]


func _autoload_path() -> String:
    var setting: String = ProjectSettings.get_setting("autoload/PlaytestLab", "")
    if setting.begins_with("*uid://"):
        return "*" + ResourceUID.ensure_path(setting.substr(1))
    return setting


func _update_project() -> void:
    var current := Protocol.read_config(CONFIG)
    if current.is_empty():
        installed.text = "Invalid playtest.json." if FileAccess.file_exists(CONFIG) else "No round installed."
    else:
        installed.text = _summary(current)
        if Protocol.timestamp(current.closes_at) <= Time.get_unix_time_from_system():
            installed.text = "Closed · " + installed.text
    var existing := _autoload_path()
    autoload_button.disabled = not existing.is_empty() and existing != "*" + AUTOLOAD
    autoload_button.text = "Add PlaytestLab autoload" if existing.is_empty() else "Remove PlaytestLab autoload"
    if autoload_button.disabled:
        autoload_button.text = "PlaytestLab name already in use"
    _update_scene(current)


func _target(root: Node) -> Node:
    var nodes := EditorInterface.get_selection().get_selected_nodes()
    if not root or nodes.size() != 1:
        return null
    var node := nodes[0]
    return node if node == root or node.owner == root else null


func _update_scene(config: Dictionary) -> void:
    var root := EditorInterface.get_edited_scene_root()
    var target := _target(root)
    var ready := _autoload_path() == "*" + AUTOLOAD and root != null
    scene_consent.disabled = not ready
    checkpoint.clear()
    if not config.is_empty():
        for point in config.definition.checkpoints:
            checkpoint.add_item(point)
    trigger.clear()
    trigger.add_item("Manual")
    if target:
        var names := PackedStringArray()
        for info in target.get_signal_list():
            names.append(info.name)
        names.sort()
        for signal_name in names:
            trigger.add_item(signal_name)
        for preferred in ["pressed", "body_entered", "timeout"]:
            if preferred in names:
                trigger.select(names.find(preferred) + 1)
                break
    trigger.disabled = not ready or not target
    scene_finish.disabled = trigger.disabled
    scene_checkpoint.disabled = trigger.disabled or checkpoint.item_count == 0
    checkpoint.disabled = scene_checkpoint.disabled
    outcome.disabled = scene_finish.disabled
    if not ready:
        scene_status.text = "Open a scene and add the PlaytestLab autoload in Configuration."
    elif not target:
        scene_status.text = "Select a single node in the scene tree."
    else:
        scene_status.text = str(root.get_path_to(target)) if target != root else str(root.name)
        if checkpoint.item_count == 0:
            scene_status.text += " · Import a round with checkpoints to enable them."


func _insert(component: Resource) -> void:
    var root := EditorInterface.get_edited_scene_root()
    var parent := root if component == Consent else _target(root)
    if not parent or _autoload_path() != "*" + AUTOLOAD:
        _update_project()
        return
    var child: Node
    var before_finish := -1
    if component == Consent:
        for existing in root.find_children("*", "CanvasLayer", true, false):
            if existing.scene_file_path == Consent.resource_path:
                scene_status.text = "This scene already has a consent screen."
                return
        child = Consent.instantiate(PackedScene.GEN_EDIT_STATE_INSTANCE)
        # Keep the game canvas editable. The component shows itself at runtime.
        child.visible = false
    else:
        var selected := trigger.get_item_text(trigger.selected) if trigger.selected > 0 else ""
        if selected and not parent.has_signal(selected):
            _update_project()
            return
        for existing in parent.get_children():
            # Godot delivers signals in connection order. Record a last checkpoint before the ending.
            if component == Checkpoint and existing.get_script() == Finish and existing.trigger_signal == selected:
                before_finish = existing.get_index()
            if existing.get_script() == component and existing.trigger_signal == selected:
                scene_status.text = "This trigger already exists. Edit it in the Inspector."
                return
        if component == Checkpoint:
            if checkpoint.selected < 0:
                return
            child = Checkpoint.new()
            child.name = "PlaytestCheckpoint"
            child.checkpoint_name = checkpoint.get_item_text(checkpoint.selected)
        else:
            child = Finish.new()
            child.name = "PlaytestFinish"
            child.outcome = outcome.get_item_text(outcome.selected)
        child.trigger_signal = selected
    var undo := get_undo_redo()
    undo.create_action("Add " + child.name, UndoRedo.MERGE_DISABLE, root)
    undo.add_do_method(parent, &"add_child", child, true)
    if before_finish >= 0:
        undo.add_do_method(parent, &"move_child", child, before_finish)
    undo.add_do_method(child, &"set_owner", root)
    undo.add_do_reference(child)
    undo.add_undo_method(parent, &"remove_child", child)
    undo.commit_action()
    scene_status.text = "Added " + str(root.get_path_to(child))


func _toggle_autoload() -> void:
    var existing := _autoload_path()
    if existing.is_empty():
        add_autoload_singleton("PlaytestLab", AUTOLOAD)
    elif existing == "*" + AUTOLOAD:
        remove_autoload_singleton("PlaytestLab")
    _update_project()


func _choose_file(path: String) -> void:
    _preview(Protocol.read_config(path))


func _preview(config: Dictionary) -> void:
    pending = {}
    if not Protocol.valid_config(config) or Protocol.matches(JSON.stringify(config), Connection.TOKEN):
        status.text = "Choose a final standard-1 JSON file up to 64 KiB. Project unchanged."
        return
    if Protocol.timestamp(config.closes_at) <= Time.get_unix_time_from_system():
        status.text = "This round has closed. Project unchanged."
        return
    pending = config
    var action := "Replace" if FileAccess.file_exists(CONFIG) else "Create"
    review.ok_button_text = action + " playtest.json"
    review_details.text = "%s res://playtest.json for the next game launch?\n\n%s" % [action, _summary(config)]
    review_details.get_parent().scroll_vertical = 0
    review.popup_centered_clamped(Vector2i(Vector2(540, 300) * EditorInterface.get_editor_scale()), 0.9)


func _install() -> void:
    var config := pending
    pending = {}
    if config.is_empty() or Protocol.timestamp(config.closes_at) <= Time.get_unix_time_from_system():
        status.text = "Round unavailable. Project unchanged."
        return
    # Write only the validated public fields. Check the new file before replacing any previous round.
    var temp := CONFIG + "." + Protocol.new_id() + ".tmp"
    var output := FileAccess.open(temp, FileAccess.WRITE)
    var written := output != null and output.store_string(JSON.stringify(config, "", true, true))
    if output:
        output.close()
    if not written or Protocol.read_config(temp) != config or DirAccess.rename_absolute(temp, CONFIG) != OK:
        if FileAccess.file_exists(temp):
            DirAccess.remove_absolute(temp)
        status.text = "Could not install playtest.json. Check project permissions and file size."
        return
    EditorInterface.get_resource_filesystem().update_file(CONFIG)
    _update_project()
    status.text = "Installed playtest.json. Restart the game to use this round."
