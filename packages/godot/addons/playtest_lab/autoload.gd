extends "playtest_client.gd"
## Optional project-wide client. Only the player can opt in through the game's controls.

func _ready() -> void:
    super()
    load_configuration()
