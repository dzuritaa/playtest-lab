extends Node
## Session-only standard-1 client for desktop Godot games. Add as a child before opting in.

const Protocol := preload("protocol.gd")
const MAX_EVENTS := 1024
const BATCH_SIZE := 16
const MAX_AGE_MS := 604800000

var last_error := ""
var _config := {}
var _tester := ""
var _run := ""
var _session := ""
var _sequence := 0
var _sharing := false
var _history: Array[Dictionary] = []
var _event_count := 0
var _sent := 0
var _sealed := 0
var _http: HTTPRequest
var _expires_at := 0
var _next_send := 0
var _backoff := 5
var _last_tick := 0
var _in_background := false
var _clock := {}


func _ready() -> void:
    process_mode = Node.PROCESS_MODE_ALWAYS


func load_configuration(path := "res://playtest.json") -> bool:
    if not _tester.is_empty():
        return _fail("Stop sharing and clear this session before changing rounds.")
    _config = Protocol.read_config(path)
    if _config.is_empty():
        return _fail("Add the final standard-1 playtest.json downloaded after opening the round.")
    last_error = ""
    return true


func label_url() -> String:
    if _config.is_empty():
        return ""
    return _config.server_url.trim_suffix("/") + "/playtests/labels/" + _config.round_id + "/"


func label_code() -> String:
    return "" if _config.is_empty() else _config.label_sha256.left(16)


func checkpoints() -> Array:
    return [] if _config.is_empty() else _config.definition.checkpoints.duplicate()


func is_sharing() -> bool:
    return _sharing


func has_active_run() -> bool:
    return _sharing and not _run.is_empty()


func deletion_id() -> String:
    return _tester


func pending_batches() -> int:
    return _history.size() - _sent


func _fail(message: String) -> bool:
    last_error = message
    return false


func is_test_round() -> bool:
    return not _config.is_empty() and _config.is_test


func can_begin_run() -> bool:
    return is_inside_tree() and OS.has_feature("pc") and _run.is_empty() and _open() and _event_count < MAX_EVENTS


func _open() -> bool:
    return not _config.is_empty() and Time.get_unix_time_from_system() < Protocol.timestamp(_config.closes_at)


func opt_in() -> bool:
    if not _tester.is_empty() or not can_begin_run():
        return _fail("Start a fresh desktop session with an open round before sharing.")
    _tester = Protocol.new_id()
    _sharing = true
    _next_send = Time.get_ticks_msec() + 1000
    _expires_at = Time.get_ticks_msec() + MAX_AGE_MS
    last_error = ""
    return true


func begin_run() -> bool:
    if not _sharing or not can_begin_run():
        return _fail("Opt in before starting a run in an open round.")
    _run = Protocol.new_id()
    _session = Protocol.new_id()
    _sequence = 0
    _last_tick = Time.get_ticks_msec()
    _clock = {"elapsed_ms": 0, "simulation_ms": 0, "planning_ms": 0, "excluded_ms": 0, "background_ms": 0}
    return _record("run_started", {})


func checkpoint(checkpoint_name: String) -> bool:
    if _config.is_empty() or checkpoint_name not in _config.definition.checkpoints:
        return _fail("Use a checkpoint declared in the build.")
    return _record("checkpoint", {"name": checkpoint_name})


## Checks only the build definition. Does not require consent or record anything.
func accepts_event(event_name: String, properties: Dictionary = {}) -> bool:
    return not _config.is_empty() and Protocol.valid_custom_event(_config.definition, event_name, properties)


func custom_event(event_name: String, properties: Dictionary = {}) -> bool:
    if not accepts_event(event_name, properties):
        return _fail("Use a declared event with exactly the properties and values allowed by the build.")
    # Valid properties are scalars. Keep a snapshot even if the game reuses the dictionary.
    return _record("custom_event", {"name": event_name, "properties": properties.duplicate()})


func finish_run(outcome := "completed") -> bool:
    if outcome not in ["completed", "failed", "abandoned"]:
        return _fail("Use completed, failed or abandoned.")
    if not _record("run_finished", {"outcome": outcome}):
        return false
    _run = ""
    return true


func _notification(what: int) -> void:
    if what in [NOTIFICATION_APPLICATION_FOCUS_OUT, NOTIFICATION_APPLICATION_FOCUS_IN]:
        _tick()
        _in_background = what == NOTIFICATION_APPLICATION_FOCUS_OUT


func _tick() -> void:
    if _run.is_empty():
        return
    var now := Time.get_ticks_msec()
    var delta_ms := now - _last_tick
    _last_tick = now
    _clock.elapsed_ms += delta_ms
    if _in_background:
        _clock.background_ms += delta_ms
    elif get_tree().paused:
        _clock.excluded_ms += delta_ms
    else:
        _clock.simulation_ms += delta_ms


func _record(kind: String, data: Dictionary) -> bool:
    if not _sharing or _run.is_empty():
        return _fail("There is no active run.")
    _tick()
    if _event_count >= MAX_EVENTS or _clock.elapsed_ms > MAX_AGE_MS:
        _run = ""
        return _fail("Recording limit reached. Export your session before clearing it.")
    if _history.size() == _sealed or _history.back().run_id != _run or _history.back().events.size() >= BATCH_SIZE:
        _history.append({
            "schema_version": "1.0", "adapter": "standard-1", "participation_version": "playtests-v1",
            "coverage": "from_start", "collection_id": _config.collection_id, "round_id": _config.round_id,
            "build_id": _config.build_id, "tester_id": _tester, "batch_id": Protocol.new_id(),
            "run_id": _run, "session_id": _session, "events": [],
        })
    _sequence += 1
    _event_count += 1
    _history.back().events.append({
        "event_id": Protocol.new_id(), "sequence": _sequence, "phase": "playtest",
        "type": kind, "clock": _clock.duplicate(), "data": data,
    })
    return true


func _process(_delta: float) -> void:
    if _expires_at and Time.get_ticks_msec() >= _expires_at:
        stop_and_clear()
        last_error = "The seven-day session limit was reached. Local records cleared."
        return
    if not _sharing:
        return
    _tick()
    if _http or pending_batches() == 0 or Time.get_ticks_msec() < _next_send:
        return
    # Freeze the first attempted payload, even if the response times out.
    _sealed = _sent + 1
    _http = HTTPRequest.new()
    _http.timeout = 15
    _http.max_redirects = 0
    _http.body_size_limit = 16384
    _http.accept_gzip = false
    add_child(_http)
    _http.request_completed.connect(_received.bind(_http))
    var endpoint: String = _config.server_url.trim_suffix("/") + "/api/playtests/v1/batches/"
    var err := _http.request(endpoint, ["Content-Type: application/json"], HTTPClient.METHOD_POST, JSON.stringify(_history[_sent], "", true, true))
    if err != OK:
        _received(HTTPRequest.RESULT_CANT_CONNECT, 0, [], PackedByteArray(), _http)


func _received(result: int, status: int, headers: PackedStringArray, body: PackedByteArray, source: HTTPRequest) -> void:
    if source != _http or not _sharing:
        return
    _http.queue_free()
    _http = null
    var now := Time.get_ticks_msec()
    if status in [408, 429] or status >= 500 or (result != HTTPRequest.RESULT_SUCCESS and status == 0):
        var delay := _backoff
        for header in headers:
            if header.to_lower().begins_with("retry-after:"):
                delay = maxi(delay, clampi(header.get_slice(":", 1).strip_edges().to_int(), 1, 86400))
        _next_send = now + delay * 1000
        _backoff = mini(300, _backoff * 2)
        last_error = "Waiting to retry. Keep the game open."
        return
    var response := JSON.new()
    if result == HTTPRequest.RESULT_SUCCESS and response.parse(body.get_string_from_utf8()) == OK:
        if status in [200, 201] and Protocol.valid_receipt(response.data, _history[_sent]):
            _sent += 1
            _backoff = 5
            _next_send = now + 5000
            last_error = ""
            return
        if status == 410 and response.data is Dictionary and response.data.get("error") is String and response.data.error == "tester_erased":
            stop_and_clear()
            last_error = "The server confirmed deletion. Local records cleared."
            return
    _sharing = false
    _run = ""
    last_error = "Upload rejected or invalid receipt. Export your record before clearing it."


func export_record() -> String:
    if _history.is_empty():
        _fail("There are no observations to export.")
        return ""
    var path := "user://playtest-export-" + Protocol.new_id() + ".json"
    var output := FileAccess.open(path, FileAccess.WRITE)
    var record := {"format_version": 1, "configuration": _config, "history_omitted": 0, "batches": _history}
    if not output or not output.store_string(JSON.stringify(record, "", true, true)):
        _fail("Cannot write export. Check storage and try again.")
        return ""
    output.close()
    return ProjectSettings.globalize_path(path)


func stop_and_clear() -> void:
    _sharing = false
    if _http:
        _http.cancel_request()
        _http.queue_free()
        _http = null
    _run = ""
    _session = ""
    _tester = ""
    _history.clear()
    _clock.clear()
    _sequence = 0
    _event_count = 0
    _sealed = 0
    _sent = 0
    _backoff = 5
    _expires_at = 0
    last_error = ""
