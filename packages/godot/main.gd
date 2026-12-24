extends ScrollContainer
## A playable checkpoint walkthrough. Playing without sharing follows the same path.

const Client := preload("res://playtest_client.gd")
const OFFLINE := ["intro", "movement", "finish"]
@export_file("*.json") var configuration_path := "res://playtest.json"
var client := Client.new()
var panel := VBoxContainer.new()
var status: Label
var share := Button.new()
var private_play := Button.new()
var advance := Button.new()
var stop := Button.new()
var save := Button.new()
var show_id := Button.new()
var identifier := LineEdit.new()
var export_path := LineEdit.new()
var steps: Array = []
var index := 0
var active := false


func _label(text: String, size := 17) -> Label:
    var label := Label.new()
    label.text = text
    label.add_theme_font_size_override("font_size", size)
    label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
    panel.add_child(label)
    return label


func _button(button: Button, text: String, action: Callable) -> void:
    button.text = text
    button.custom_minimum_size.y = 40
    button.pressed.connect(action)
    panel.add_child(button)


func _ready() -> void:
    add_child(client)
    var configured := client.load_configuration(configuration_path)
    steps = client.checkpoints() if configured else OFFLINE.duplicate()
    var margin := MarginContainer.new()
    margin.size_flags_horizontal = Control.SIZE_EXPAND_FILL
    for side in ["left", "right", "top", "bottom"]:
        margin.add_theme_constant_override("margin_" + side, 28)
    add_child(margin)
    panel.add_theme_constant_override("separation", 12)
    margin.add_child(panel)

    _label("Playtest Lab    /    Godot", 26)
    _label("Follow the checkpoints with or without sharing. If you agree, the game sends run starts, checkpoints, outcomes, relative times and random IDs. Detailed records expire after six calendar months.")
    if configured:
        _label("Data label code    " + client.label_code())
        var link := LinkButton.new()
        link.text = "Read the data label and deletion instructions"
        link.uri = client.label_url()
        panel.add_child(link)
        _label(client.label_url(), 14)
    _button(private_play, "Play without sharing", _start.bind(false))
    _button(share, "I agree to share this session and play", _start.bind(true))
    share.disabled = not configured
    _button(advance, "", _advance)
    advance.hide()
    _button(show_id, "Show my deletion ID", _show_id)
    _button(save, "Export my local record", _save)
    _button(stop, "Stop sharing and clear this session", _stop)
    for field in [identifier, export_path]:
        field.editable = false
        field.hide()
        panel.add_child(field)
    _label("Keep your ID for deletion requests. Stopping clears memory and cancels pending uploads. Earlier uploads and saved exports remain. Closing the game clears the session.")
    status = _label("")
    _refresh()


func _start(sharing: bool) -> void:
    if sharing and not client.is_sharing() and not client.opt_in():
        return
    if sharing and not client.begin_run():
        return
    active = true
    index = 0
    _refresh()


func _advance() -> void:
    if index < steps.size():
        if client.is_sharing():
            client.checkpoint(steps[index])
        index += 1
    else:
        if client.is_sharing():
            client.finish_run()
        active = false
    _refresh()


func _refresh() -> void:
    if client.deletion_id().is_empty():
        identifier.clear()
        identifier.hide()
        export_path.clear()
        export_path.hide()
        show_id.text = "Show my deletion ID"
    private_play.visible = not active and client.deletion_id().is_empty()
    share.visible = not active and (client.is_sharing() or client.deletion_id().is_empty())
    share.text = "Play another run and share" if client.is_sharing() else "I agree to share this session and play"
    advance.visible = active
    advance.text = "Reach checkpoint    /    " + steps[index] if index < steps.size() else "Finish run"
    for button in [show_id, save, stop]:
        button.visible = not client.deletion_id().is_empty()


func _process(_delta: float) -> void:
    var state := "Sharing off."
    if client.is_sharing():
        state = "Pending batches    %s" % client.pending_batches() if client.pending_batches() else "Uploads confirmed."
    if not client.last_error.is_empty():
        state += " " + client.last_error
    if status.text != state:
        status.text = state
        _refresh()


func _show_id() -> void:
    identifier.text = client.deletion_id()
    identifier.visible = not identifier.visible
    show_id.text = "Hide my deletion ID" if identifier.visible else "Show my deletion ID"


func _save() -> void:
    export_path.text = client.export_record()
    export_path.visible = not export_path.text.is_empty()


func _stop() -> void:
    client.stop_and_clear()
    _refresh()
