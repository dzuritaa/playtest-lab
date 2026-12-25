@tool
extends "trigger.gd"
## Records each visit to a declared checkpoint during an active run.

@export var checkpoint_name: String = "":
    set(value):
        checkpoint_name = value
        update_configuration_warnings()


func _validate_property(property: Dictionary) -> void:
    super(property)
    if property.name == "checkpoint_name":
        var config := Protocol.read_config(CONFIG)
        property.hint = PROPERTY_HINT_ENUM
        property.hint_string = "" if config.is_empty() else ",".join(config.definition.checkpoints)


func _warnings(config: Dictionary) -> PackedStringArray:
    var warnings := super(config)
    if not config.is_empty() and checkpoint_name not in config.definition.checkpoints:
        warnings.append("Select a checkpoint declared in playtest.json.")
    return warnings


func _trigger() -> void:
    reach()


func reach() -> bool:
    var client := _active_client()
    return client != null and client.checkpoint(checkpoint_name)
