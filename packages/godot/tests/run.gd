extends SceneTree
## Integration test driven by test_client.py with an isolated synthetic round.

const Client := preload("res://playtest_client.gd")
const Protocol := preload("res://protocol.gd")


func _initialize() -> void:
    create_timer(10.0).timeout.connect(func(): quit(1))
    _test.call_deferred()


func _test() -> void:
    var path := OS.get_cmdline_user_args()[0]
    var demo := preload("res://main.tscn").instantiate()
    demo.configuration_path = path
    root.add_child(demo)
    assert(not demo.share.disabled)
    demo.private_play.pressed.emit()
    for index in 4:
        demo.advance.pressed.emit()
    assert(not demo.active and demo.client.pending_batches() == 0 and demo.client.deletion_id().is_empty())
    demo.share.pressed.emit()
    demo.show_id.pressed.emit()
    assert(demo.identifier.visible and demo.identifier.text == demo.client.deletion_id())
    demo.stop.pressed.emit()
    assert(not demo.identifier.visible and demo.identifier.text == "" and demo.client.pending_batches() == 0)
    demo.queue_free()
    var client := Client.new()
    root.add_child(client)
    for bad in ["http://example.org", "https://user@host", "https://trusted.example/path",
            "http://localhost.invalid", "https://host:99999", "http://127.0.0.1?test", "ftp://localhost"]:
        assert(not Protocol.valid_origin(bad))
    for good in ["https://play.example", "https://play.example:8443/", "http://localhost:8000", "http://[::1]"]:
        assert(Protocol.valid_origin(good))
    var config: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(path))
    for invalid in [{"label_status": "draft"}, {"build_id": "bad"}, {"closes_at": "tomorrow"},
            {"is_test": 1}, {"definition": {"version": 1, "events": [], "checkpoints": ["x", "x"]}}]:
        assert(not Protocol.valid_config(config.merged(invalid, true)))
    assert(client.load_configuration(path))
    assert(client.label_code() == config.label_sha256.left(16))
    assert(client.deletion_id().is_empty() and not client.is_sharing())
    assert(not client.begin_run() and not client.checkpoint("intro") and not client.finish_run())
    assert(client.pending_batches() == 0 and client.export_record().is_empty())
    assert(client.opt_in())
    var id := client.deletion_id()
    assert(Protocol.matches(id, Protocol.ID))
    assert(not client.load_configuration(path) and not client.opt_in())
    assert(client.begin_run() and not client.begin_run())
    assert(not client.checkpoint("undeclared"))
    for checkpoint in client.checkpoints():
        assert(client.checkpoint(checkpoint))
    assert(not client.finish_run("bad"))
    assert(client.finish_run() and not client.finish_run())
    assert(client.pending_batches() == 1)
    var batch: Dictionary = client._history.front()
    var receipt := {"batch_id": batch.batch_id, "receipt_id": Protocol.new_id(), "accepted_events": 5,
            "accepted_comment": false, "run_expires_at": "2030-01-01T00:00:00Z"}
    assert(Protocol.valid_receipt(receipt, batch))
    for invalid in [{"batch_id": Protocol.new_id()}, {"receipt_id": "bad"}, {"accepted_events": 4},
            {"accepted_comment": true}, {"accepted_events": "5"}, {"run_expires_at": "bad"}]:
        assert(not Protocol.valid_receipt(receipt.merged(invalid, true), batch))
    var deadline := Time.get_ticks_msec() + 8000
    while client.pending_batches() > 0 and client.is_sharing() and Time.get_ticks_msec() < deadline:
        await process_frame
    assert(client.pending_batches() == 0 and client.is_sharing(), client.last_error)
    assert(not client.export_record().is_empty())
    assert(client.begin_run() and client.deletion_id() == id)
    assert(client._history.back().run_id != batch.run_id)
    client.stop_and_clear()
    assert(client.pending_batches() == 0 and client.deletion_id().is_empty() and not client.is_sharing())
    assert(client.export_record().is_empty())
    assert(client.opt_in() and client.deletion_id() != id and client.begin_run())
    for i in Client.MAX_EVENTS - 1:
        assert(client.checkpoint("intro"))
    assert(not client.checkpoint("intro"))
    assert(client.pending_batches() == Client.MAX_EVENTS / Client.BATCH_SIZE)
    client.stop_and_clear()
    assert(client.opt_in() and client.begin_run())
    var first: Dictionary = client._history.front().duplicate(true)
    client._http = HTTPRequest.new()
    client.add_child(client._http)
    client._sealed = 1
    client._received(HTTPRequest.RESULT_SUCCESS, 429, ["Retry-After: 14"], PackedByteArray(), client._http)
    assert(client._next_send >= Time.get_ticks_msec() + 13000)
    assert(client.is_sharing() and client.checkpoint("movement") and client.pending_batches() == 2)
    assert(client._history.front() == first)
    client._http = HTTPRequest.new()
    client.add_child(client._http)
    client._received(HTTPRequest.RESULT_SUCCESS, 200, [], "{}".to_utf8_buffer(), client._http)
    assert(not client.is_sharing() and client.pending_batches() == 2 and client.deletion_id() != "")
    client.stop_and_clear()
    assert(client.opt_in() and client.begin_run())
    client._http = HTTPRequest.new()
    client.add_child(client._http)
    var erased := JSON.stringify({"error": "tester_erased"}).to_utf8_buffer()
    client._received(HTTPRequest.RESULT_SUCCESS, 410, [], erased, client._http)
    assert(not client.is_sharing() and client.deletion_id().is_empty() and client.pending_batches() == 0)
    assert(client.opt_in() and client.begin_run())
    client._expires_at = 1
    client._process(0.1)
    assert(not client.is_sharing() and client.deletion_id().is_empty() and client.pending_batches() == 0)
    print("GODOT PLAYTEST PASS")
    quit()
