@tool
extends "trigger.gd"
## Ends the active run with the selected outcome.

@export_enum("completed", "failed", "abandoned") var outcome: String = "completed"


func _trigger() -> void:
    finish()


func finish() -> bool:
    var client := _active_client()
    return client != null and client.finish_run(outcome)
