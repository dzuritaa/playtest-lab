extends SceneTree
## Integration test for Playtest Lab Godot scene components with no gameplay code.

var _play_requests := 0


func _initialize() -> void:
    create_timer(15.0).timeout.connect(func(): quit(1))
    _test.call_deferred()


func _test() -> void:
    var client := root.get_node("/root/PlaytestLab")
    assert(client != null and not client.label_code().is_empty())

    var level := preload("res://components.tscn").instantiate()
    var consent := level.get_node("PlaytestConsent")
    var steps := level.get_node("Center/Steps")
    consent.play_requested.connect(func(): _play_requests += 1)
    root.add_child(level)

    # Panel opens on enter; component triggers do not record before consent.
    assert(consent.private_play.is_visible_in_tree())
    assert(consent.share.is_visible_in_tree() and not consent.share.disabled)
    assert(not steps.get_node("Intro").visible)
    assert(not steps.get_node("Intro/PlaytestCheckpoint").reach())
    assert(not steps.get_node("Finish/PlaytestFinish").finish())
    assert(not client.is_sharing() and not client.has_active_run())
    assert(client.deletion_id().is_empty() and client.pending_batches() == 0)

    # Private play closes the panel, emits play_requested, and records nothing.
    consent.private_play.pressed.emit()
    assert(_play_requests == 1)
    assert(not consent.private_play.is_visible_in_tree() and not consent.share.is_visible_in_tree())
    _play_level(steps)
    assert(not client.is_sharing() and not client.has_active_run())
    assert(client.deletion_id().is_empty() and client.pending_batches() == 0)

    # Re-open via prompt(), opt in, and automatically start a run.
    steps.get_node("Replay").pressed.emit()
    assert(consent.share.is_visible_in_tree() and not consent.share.disabled)
    consent.share.pressed.emit()
    assert(_play_requests == 2)
    assert(not consent.share.is_visible_in_tree())
    assert(client.is_sharing() and client.has_active_run())
    assert(not client.deletion_id().is_empty() and client.pending_batches() == 1)

    _play_level(steps)
    assert(not client.has_active_run() and client.is_sharing())
    steps.get_node("Finish").pressed.emit()
    assert(not client.has_active_run() and client.is_sharing())

    # Wait for the real receipt from Django while the session still exists.
    var deadline := Time.get_ticks_msec() + 10000
    while client.pending_batches() > 0 and client.is_sharing() and Time.get_ticks_msec() < deadline:
        await process_frame
    assert(client.pending_batches() == 0 and client.is_sharing(), client.last_error)
    assert(not client.deletion_id().is_empty())

    # Re-open with an active session and stop sharing.
    consent.prompt()
    assert(consent.stop.is_visible_in_tree() and not consent.stop.disabled)
    consent.get_node("%ShowID").pressed.emit()
    assert(consent.get_node("%Record").text == client.deletion_id())
    consent.get_node("%Export").pressed.emit()
    assert(FileAccess.file_exists(consent.get_node("%Record").text))
    consent.stop.pressed.emit()
    assert(not consent.get_node("%Record").visible and consent.get_node("%Record").text.is_empty())
    assert(not client.is_sharing() and not client.has_active_run())
    assert(client.deletion_id().is_empty() and client.pending_batches() == 0)

    _check_area_and_endings(client)
    print("GODOT COMPONENTS PASS")
    quit()


func _play_level(steps: Node) -> void:
    for step in ["Intro", "Movement", "Finish"]:
        var button := steps.get_node(step) as Button
        assert(button.is_visible_in_tree())
        button.pressed.emit()
        assert(not button.visible)
    assert(steps.get_node("Replay").visible)


func _check_area_and_endings(client: Node) -> void:
    # These extra runs are cleared locally before any upload can start.
    var gate := Area2D.new()
    var actor := CharacterBody2D.new()
    root.add_child(gate)
    root.add_child(actor)
    var point := preload("res://addons/playtest_lab/checkpoint.gd").new()
    point.trigger_signal = "body_entered"
    point.actor_group = "player"
    point.checkpoint_name = "movement"
    gate.add_child(point)
    var ending := preload("res://addons/playtest_lab/finish.gd").new()
    gate.add_child(ending)
    assert(client.opt_in())
    for outcome in ["failed", "abandoned"]:
        assert(client.begin_run())
        gate.body_entered.emit(actor)
        actor.add_to_group("player")
        gate.body_entered.emit(actor)
        actor.remove_from_group("player")
        ending.outcome = outcome
        assert(ending.finish() and not ending.finish())
        var events: Array = client._history.back().events
        assert(events.size() == 3 and events[1].data == {"name": "movement"})
        assert(events[2].data == {"outcome": outcome})
    client.stop_and_clear()
