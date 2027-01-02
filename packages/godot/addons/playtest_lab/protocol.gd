@tool
extends RefCounted
## Validation for a final standard-1 configuration, custom events and the server's receipt.

const ID := "^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\\z"
const NAME := "^[a-z][a-z0-9_]{0,47}\\z"
const ORIGIN := "^(https?)://([a-zA-Z0-9.-]+|\\[::1\\])(?::([0-9]{1,5}))?/?\\z"
const TIMESTAMP := "^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d{1,6})?(?:Z|\\+00:00)\\z"
const LABEL_SHA := "^[0-9a-f]{64}\\z"
const CONFIG_KEYS := ["format_version", "adapter", "build_id", "round_id", "collection_id",
        "is_test", "server_url", "closes_at", "label_status", "label_sha256", "definition"]

static var _regex_cache: Dictionary = {}


static func _regex(pattern: String) -> RegEx:
    var compiled: RegEx = _regex_cache.get(pattern)
    if compiled == null:
        compiled = RegEx.create_from_string(pattern)
        _regex_cache[pattern] = compiled
    return compiled


static func new_id() -> String:
    var raw := Crypto.new().generate_random_bytes(16)
    raw[6] = (raw[6] & 15) | 64
    raw[8] = (raw[8] & 63) | 128
    var hex := raw.hex_encode()
    return "%s-%s-%s-%s-%s" % [hex.left(8), hex.substr(8, 4), hex.substr(12, 4), hex.substr(16, 4), hex.right(12)]


static func matches(value: Variant, pattern: String) -> bool:
    return value is String and _regex(pattern).search(value) != null


static func exact_keys(value: Variant, keys: Array) -> bool:
    return value is Dictionary and value.size() == keys.size() and value.has_all(keys)


static func valid_origin(value: Variant) -> bool:
    if not value is String or value.length() > 2048:
        return false
    var parts := _regex(ORIGIN).search(value)
    if not parts:
        return false
    var port := parts.get_string(3)
    if not port.is_empty() and (int(port) < 1 or int(port) > 65535):
        return false
    return parts.get_string(1) == "https" or parts.get_string(2) in ["127.0.0.1", "localhost", "[::1]"]


static func timestamp(value: Variant) -> int:
    # The Django server emits timestamps in UTC.
    if not matches(value, TIMESTAMP):
        return -1
    var seconds := Time.get_unix_time_from_datetime_string(value.left(19))
    return seconds if Time.get_datetime_string_from_unix_time(seconds) == value.left(19) else -1


static func names(values: Variant, limit: int) -> bool:
    if not values is Array or values.size() > limit:
        return false
    var seen := {}
    for value in values:
        if not matches(value, NAME) or seen.has(value):
            return false
        seen[value] = true
    return true


static func number(value: Variant) -> bool:
    return (value is int or value is float) and is_finite(value)


static func valid_field(field: Variant) -> bool:
    if not field is Dictionary or not matches(field.get("name"), NAME):
        return false
    match field.get("type"):
        "boolean":
            return field.size() == 2
        "enum":
            return field.size() == 3 and names(field.get("choices"), 16) and not field.choices.is_empty()
        "number", "integer":
            return (field.size() == 4 and number(field.get("min")) and number(field.get("max"))
                    and field.min >= -1e9 and field.max <= 1e9 and field.min <= field.max)
    return false


static func valid_definition(value: Variant) -> bool:
    if not exact_keys(value, ["version", "checkpoints", "events"]):
        return false
    if not number(value.version) or value.version != 1 or not names(value.checkpoints, 32):
        return false
    if not value.events is Array or value.events.size() > 24:
        return false
    var seen := {}
    var fields := 0
    for event in value.events:
        if not exact_keys(event, ["name", "fields"]) or not matches(event.name, NAME) or seen.has(event.name):
            return false
        if not event.fields is Array or event.fields.size() > 8:
            return false
        seen[event.name] = {}
        for field in event.fields:
            if not valid_field(field) or seen[event.name].has(field.name):
                return false
            seen[event.name][field.name] = true
            fields += 1
    return fields <= 96


static func valid_custom_event(definition: Dictionary, event_name: String, properties: Dictionary) -> bool:
    for event in definition.events:
        if event.name != event_name:
            continue
        if properties.size() != event.fields.size():
            return false
        # Dictionary lookups also match StringName keys. Require JSON strings before lookup.
        for key in properties:
            if not key is String:
                return false
        for field in event.fields:
            var value: Variant = properties.get(field.name)
            match field.type:
                "boolean":
                    if not value is bool:
                        return false
                "enum":
                    if not value is String or value not in field.choices:
                        return false
                "number", "integer":
                    if not number(value) or value < field.min or value > field.max:
                        return false
                    if field.type == "integer" and value != floorf(value):
                        return false
        return true
    return false


static func read_config(path: String) -> Dictionary:
    var file := FileAccess.open(path, FileAccess.READ)
    if not file or file.get_length() > 65536:
        return {}
    var document := JSON.new()
    if document.parse(file.get_as_text()) != OK or not valid_config(document.data):
        return {}
    return document.data


static func valid_config(value: Variant) -> bool:
    if not exact_keys(value, CONFIG_KEYS):
        return false
    for key in ["round_id", "collection_id", "build_id"]:
        if not matches(value[key], ID):
            return false
    return (number(value.format_version) and value.format_version == 1
            and value.adapter is String and value.adapter == "standard-1" and value.is_test is bool
            and value.label_status is String and value.label_status == "final"
            and matches(value.label_sha256, LABEL_SHA) and valid_origin(value.server_url)
            and timestamp(value.closes_at) > 0 and valid_definition(value.definition))


static func valid_receipt(value: Variant, batch: Dictionary) -> bool:
    return (value is Dictionary and matches(value.get("receipt_id"), ID)
            and value.get("batch_id") is String and value.batch_id == batch.batch_id
            and number(value.get("accepted_events")) and value.accepted_events == batch.events.size()
            and value.get("accepted_comment") is bool and not value.accepted_comment
            and timestamp(value.get("run_expires_at")) > 0)
