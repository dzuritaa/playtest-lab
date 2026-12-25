@tool
extends Node
## Editor pairing is scoped to this node's lifetime. Never persist the bearer token.

signal updated
signal configuration_received(config: Dictionary)

const Protocol := preload("protocol.gd")
const TOKEN := "ptl_[A-Za-z0-9_-]{43}"

var rounds: Array = []
var busy := false
var connected := false
var message := ""

var _server := ""
var _endpoint := ""
var _token := ""
var _http: HTTPRequest


func connect_project(server: String, project: String, token: String) -> void:
    _reset()
    server = server.strip_edges()
    project = project.strip_edges()
    token = token.strip_edges()
    if not Protocol.valid_origin(server):
        _status("Enter an HTTPS server URL or a loopback development address.")
        return
    if not Protocol.matches(project, Protocol.ID) or not Protocol.matches(token, "^" + TOKEN + "\\z"):
        _status("Check the project ID and temporary token.")
        return
    _server = server.trim_suffix("/")
    _endpoint = _server + "/api/playtests/v1/projects/" + project + "/rounds/"
    _token = token
    refresh_rounds()


func refresh_rounds() -> void:
    _request("rounds")


func fetch_configuration(index: int) -> void:
    _request("config", index)


func send_probe(index: int) -> void:
    _request("probe", index)


func disconnect_project() -> void:
    _reset()
    _status("Disconnected.")


func _exit_tree() -> void:
    _reset()


func _reset() -> void:
    if _http:
        _http.cancel_request()
        _http.queue_free()
        _http = null
    _token = ""
    _server = ""
    _endpoint = ""
    rounds = []
    connected = false
    busy = false


func _status(text: String) -> void:
    message = text
    updated.emit()


func _valid_round(item: Variant) -> bool:
    return (item is Dictionary and Protocol.matches(item.get("round_id"), Protocol.ID)
            and item.get("name") is String and item.name.length() <= 243
            and item.get("browser_origin") is String and item.browser_origin.length() <= 200
            and item.get("is_test") is bool and item.get("accepts_collection") is bool)


func _request(action: String, index := -1) -> void:
    if busy:
        return
    if _token.is_empty() or not is_inside_tree():
        _reset()
        _status("Connect a project first.")
        return
    var url := _endpoint
    var selected := {}
    if action != "rounds":
        if not connected or index < 0 or index >= rounds.size() or not _valid_round(rounds[index]):
            _status("Choose an available round.")
            return
        selected = rounds[index].duplicate()
        if action == "probe" and (not selected.is_test or not selected.accepts_collection):
            _status("Choose a synthetic round with collection enabled.")
            return
        url += selected.round_id + "/" + action + "/"

    _http = HTTPRequest.new()
    _http.timeout = 15
    _http.max_redirects = 0
    _http.body_size_limit = 262144
    _http.accept_gzip = false
    add_child(_http)
    _http.request_completed.connect(_received.bind(_http, action, selected))
    var method := HTTPClient.METHOD_POST if action == "probe" else HTTPClient.METHOD_GET
    if _http.request(url, ["Authorization: Bearer " + _token], method) != OK:
        _received(HTTPRequest.RESULT_CANT_CONNECT, 0, [], PackedByteArray(), _http, action, selected)
        return
    busy = true
    _status("Contacting the server…")


func _received(result: int, status: int, _headers: PackedStringArray, body: PackedByteArray,
        source: HTTPRequest, action: String, selected: Dictionary) -> void:
    if source != _http:
        return
    _http.queue_free()
    _http = null
    busy = false
    var response := JSON.new()
    if result == HTTPRequest.RESULT_SUCCESS and status == 200 and response.parse(body.get_string_from_utf8()) == OK:
        var data: Variant = response.data
        if data is Dictionary and data.get("ok") is bool and data.ok and _accept(action, selected, data):
            return
    if action == "rounds" or status in [401, 403]:
        _reset()
    if status != 0 and status != 200:
        _status("HTTP %d. Check the token, project and round availability." % status)
    else:
        _status("Request failed or invalid response. Check the server and round.")


func _accept(action: String, selected: Dictionary, data: Dictionary) -> bool:
    match action:
        "rounds":
            if not data.get("rounds") is Array or data.rounds.size() > 100:
                return false
            var seen := {}
            for item in data.rounds:
                if not _valid_round(item) or seen.has(item.round_id) or _token in item.name:
                    return false
                seen[item.round_id] = true
            rounds = data.rounds
            connected = true
            _status("Open a standard round in the panel first." if rounds.is_empty() else "Connected. Choose a round.")
        "config":
            var config: Variant = data.get("configuration")
            if (not Protocol.valid_config(config) or config.round_id != selected.round_id
                    or config.is_test != selected.is_test or config.server_url.trim_suffix("/") != _server):
                return false
            var encoded := JSON.stringify(config, "", true, true)
            if encoded.to_utf8_buffer().size() > 65536 or Protocol.matches(encoded, TOKEN):
                return false
            if Protocol.timestamp(config.closes_at) <= Time.get_unix_time_from_system():
                _status("This round has closed. Refresh the list.")
                return true
            message = "Configuration received."
            configuration_received.emit(config)
            updated.emit()
        "probe":
            # A probe contains a start, up to three checkpoints and a finish.
            var count: Variant = data.get("accepted_events")
            if (not data.get("round_id") is String or data.round_id != selected.round_id
                    or not Protocol.number(count) or count < 2 or count > 5 or count != floorf(count)):
                return false
            _status("Server accepted %d synthetic observations." % count)
    return true
