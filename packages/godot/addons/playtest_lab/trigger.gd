@tool
extends Node
## Connects a parent signal during gameplay only.

const Client := preload("playtest_client.gd")
const Protocol := preload("protocol.gd")
const CONFIG := "res://playtest.json"
const ACTOR_SIGNALS := ["body_entered", "area_entered"]

## Leave empty to trigger manually.
@export var trigger_signal: String = "":
    set(value):
        trigger_signal = value
        if Engine.is_editor_hint():
            notify_property_list_changed()
            update_configuration_warnings()
        elif is_inside_tree():
            _update_trigger()

## Only accept bodies or areas in this group. Leave empty to accept all.
@export var actor_group: String = ""

var _source: Signal


func _validate_property(property: Dictionary) -> void:
    if property.name == "trigger_signal" and get_parent():
        var names := PackedStringArray([""])
        for info in get_parent().get_signal_list():
            names.append(info.name)
        names.sort()
        property.hint = PROPERTY_HINT_ENUM
        property.hint_string = ",".join(names)
    elif property.name == "actor_group" and trigger_signal not in ACTOR_SIGNALS:
        property.usage &= ~PROPERTY_USAGE_EDITOR


func _get_configuration_warnings() -> PackedStringArray:
    return _warnings(Protocol.read_config(CONFIG))


func _warnings(config: Dictionary) -> PackedStringArray:
    var warnings := PackedStringArray()
    if config.is_empty():
        warnings.append("Import a valid final playtest.json in Project → Tools → Playtest Lab.")
    if not trigger_signal.is_empty() and (not get_parent() or not get_parent().has_signal(trigger_signal)):
        warnings.append("The parent has no '%s' signal. Choose another signal or clear it for manual use." % trigger_signal)
    return warnings


func _enter_tree() -> void:
    if not Engine.is_editor_hint():
        _update_trigger()


func _exit_tree() -> void:
    _disconnect_trigger()


func _disconnect_trigger() -> void:
    if not _source.is_null():
        _source.disconnect(_on_trigger)
        _source = Signal()


func _update_trigger() -> void:
    _disconnect_trigger()
    if not trigger_signal.is_empty() and get_parent().has_signal(trigger_signal):
        _source = Signal(get_parent(), trigger_signal)
        _source.connect(_on_trigger)


func _on_trigger(...args: Array) -> void:
    if trigger_signal in ACTOR_SIGNALS and not actor_group.is_empty():
        if args.is_empty() or not args[0] is Node or not args[0].is_in_group(actor_group):
            return
    _trigger()


func _trigger() -> void:
    pass


func _active_client() -> Client:
    if Engine.is_editor_hint() or not is_inside_tree():
        return null
    var client := get_node_or_null("/root/PlaytestLab") as Client
    return client if client and client.has_active_run() else null
