extends SceneTree
## Read-only E1 probe. Replays an existing rule trace; never opens user:// saves.
## godot --headless --path <game>/godot --script <absolute-path-to-this-script>

func _init() -> void:
	var checks = load("res://tests/test_case.gd").new()
	var trace_path := "res://tests/golden/strategy-early-rlyeh.json.gz"
	var bytes := FileAccess.get_file_as_bytes(trace_path).decompress_dynamic(-1, FileAccess.COMPRESSION_GZIP)
	var trace: Dictionary = JSON.parse_string(bytes.get_string_from_utf8())
	var state := GameEngine.create_game_state(trace.difficulty, trace.seed)
	var operations: Array = []
	var reloaded := false
	var resume_save := {}
	for step in trace.steps:
		for command in step.commands:
			var before := state
			var result: Dictionary
			match command.op:
				"place": result = GameEngine.place_starting_foothold(state, command.region)
				"action": result = GameEngine.perform_action(state, command.id, command.region)
				"doctrine": result = GameEngine.choose_specialization(state, command.choice)
				"awaken": result = GameEngine.start_awakening(state)
			if not checks.check_eq(result.ok, command.ok, "Trace command outcome"):
				push_error(str(checks.failures))
				quit(1)
				return
			state = result.state
			if result.ok:
				operations.append({
					"command": command.op, "action": command.get("id"),
					"region": command.get("region"), "doctrine": command.get("choice"),
					"month": before.elapsedMonths, "phase_before": before.status,
					"phase_after": state.status,
					"spent": {"influence": state.telemetry.influenceSpent - before.telemetry.influenceSpent,
						"dread": state.telemetry.dreadSpent - before.telemetry.dreadSpent,
						"followers": state.telemetry.sacrificed - before.telemetry.sacrificed},
				})
		state = GameEngine.advance_simulation(state, step.months)
		if not reloaded and state.elapsedMonths >= 100:
			var save := SaveData.default_save()
			save.state = state
			resume_save = save.duplicate(true)
			var decoded = SaveData.decode_save(JSON.stringify(save))
			if decoded == null or not checks.check_eq(decoded.state, state, "In-memory save/reload"):
				push_error(str(checks.failures))
				quit(1)
				return
			state = decoded.state
			reloaded = true
	if not checks.check_eq(state.status, trace.final, "Trace ending"):
		push_error(str(checks.failures))
		quit(1)
		return
	print("PLAYTEST_PROBE=" + JSON.stringify({"trace": trace_path, "difficulty": trace.difficulty,
		"seed": trace.seed, "save_reload_verified": reloaded, "operations": operations, "legacy_save": resume_save,
		"report": JSON.parse_string(SaveData.export_telemetry(state))}))
	quit()
