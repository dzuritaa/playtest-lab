extends CanvasLayer
## Use play_requested to start gameplay for either choice. The overlay never pauses the tree.

signal play_requested

const Client := preload("playtest_client.gd")

@export_enum("Auto", "English", "Español") var language := 0
## Turn off in a level that only needs the session controls.
@export var prompt_on_start := true
## Explain any game-specific observations in the player's language.
@export_multiline var observation_note := ""

@onready var client := get_node_or_null("/root/PlaytestLab") as Client
@onready var private_play: Button = %Private
@onready var share: Button = %Share
@onready var stop: Button = %Stop

var _spanish := false
var _choosing := false
var _previous_focus: Control
var _next_refresh := 0


func _ready() -> void:
    show()
    process_mode = Node.PROCESS_MODE_ALWAYS
    _spanish = language == 2 or (language == 0 and TranslationServer.get_locale().begins_with("es"))
    private_play.text = _copy("Play without sharing", "Jugar sin compartir")
    %Back.text = _copy("Back to game", "Volver al juego")
    %ShowID.text = _copy("Show my deletion ID", "Ver mi ID de borrado")
    %Export.text = _copy("Export my record", "Exportar mi registro")
    %LabelLink.text = _copy("Data label and deletion contact ↗", "Datos y contacto de borrado ↗")
    %LabelLink.visible = client != null and not client.label_url().is_empty()
    if %LabelLink.visible:
        %LabelLink.uri = client.label_url()
        %Info.text = _copy("Label code   ", "Código de etiqueta   ") + client.label_code()
        if client.is_test_round():
            %Brand.text += _copy("    /    TEST ROUND", "    /    RONDA DE PRUEBA")
    %Info.visible = %LabelLink.visible
    %Privacy.visible = %LabelLink.visible
    %Description.text = _copy(
        "Sharing is optional. The game sends checkpoints, declared actions, timing, outcomes and random IDs. Detailed records expire after six months.",
        "Compartir es opcional. El juego envía puntos de control, acciones declaradas, tiempos, resultados e identificadores aleatorios. Los registros detallados caducan a los seis meses.")
    if not %LabelLink.visible:
        %Description.text = _copy("Sharing is unavailable. You can still play.", "Puedes jugar sin compartir datos.")
    elif not observation_note.is_empty():
        %Description.text += "\n" + observation_note
    %Privacy.text = _copy(
        "Save your ID before leaving. Closing or clearing removes pending uploads and local history. Earlier uploads and exports remain.",
        "Guarda tu ID antes de salir. Al cerrar o borrar se pierden los envíos pendientes y el historial local. Los envíos anteriores y las exportaciones se conservan.")
    private_play.pressed.connect(_play.bind(false))
    share.pressed.connect(_play.bind(true))
    $Badge.pressed.connect(_open_controls)
    %Back.pressed.connect(_minimize)
    %ShowID.pressed.connect(func(): _display(client.deletion_id()))
    %Export.pressed.connect(func(): _display(client.export_record()))
    stop.pressed.connect(_stop)
    $Shade.resized.connect(_fit)
    %Body.minimum_size_changed.connect(_fit)
    _fit()
    if prompt_on_start and not (client and client.has_active_run()):
        prompt()
    else:
        _minimize()


func _copy(english: String, spanish: String) -> String:
    return spanish if _spanish else english


func _fit() -> void:
    var available: Vector2 = ($Shade.size - Vector2(72, 72)).max(Vector2(1, 1))
    %Scroll.custom_minimum_size = Vector2(464, %Body.get_combined_minimum_size().y).min(available)


func prompt() -> void:
    _choosing = not (client and client.has_active_run())
    _open_controls()


func _open_controls() -> void:
    _previous_focus = get_viewport().gui_get_focus_owner()
    $Badge.hide()
    $Shade.show()
    %Scroll.scroll_vertical = 0
    _refresh()
    if private_play.visible:
        private_play.grab_focus()
    else:
        %Back.grab_focus()


func _minimize() -> void:
    _choosing = false
    _display("")
    $Shade.hide()
    $Badge.show()
    if is_instance_valid(_previous_focus) and _previous_focus.is_visible_in_tree():
        _previous_focus.grab_focus()
    _refresh()


func _play(shared: bool) -> void:
    if not $Shade.visible or (client and client.has_active_run()):
        return
    if shared:
        if not client or (not client.is_sharing() and not client.opt_in()) or not client.begin_run():
            _refresh()
            return
    elif client and client.is_sharing():
        return
    _minimize()
    play_requested.emit()


func _display(value: String) -> void:
    %Record.text = value
    %Record.visible = not value.is_empty()
    if %Record.visible:
        %Record.grab_focus()
        %Record.select_all()


func _stop() -> void:
    if client:
        client.stop_and_clear()
    _display("")
    _refresh()
    (private_play if _choosing else %Back).grab_focus()


func _process(_delta: float) -> void:
    if Time.get_ticks_msec() >= _next_refresh:
        _refresh()


func _refresh() -> void:
    _next_refresh = Time.get_ticks_msec() + 200
    var sharing := client != null and client.is_sharing()
    var retained := client != null and not client.deletion_id().is_empty()
    var active := client != null and client.has_active_run()
    var state := _copy("Sharing off", "Sin compartir")
    if sharing:
        state = _copy("Sharing", "Compartiendo") if active else _copy("Run ended", "Partida finalizada")
        var count := client.pending_batches()
        if count:
            state += _copy(" · %d pending", " · %d pendiente" if count == 1 else " · %d pendientes") % count
        else:
            state += _copy(" · Sent", " · Enviado")
    elif retained:
        state = _copy("Upload stopped", "Envío detenido")
    $Badge.text = "Playtest · " + state
    if not $Shade.visible:
        return
    var asking: bool = _choosing and not retained and %LabelLink.visible
    %Title.text = _copy("Share this playtest?", "¿Compartir esta prueba?") if asking else state
    %Status.text = ""
    if %LabelLink.visible and not active and not client.can_begin_run():
        %Status.text = _copy("No new shared runs available.", "No se pueden compartir más partidas.")
    elif client and %LabelLink.visible and not client.last_error.is_empty():
        %Status.text = client.last_error
    %Status.visible = not %Status.text.is_empty()
    private_play.visible = not sharing and _choosing
    share.visible = not active and (sharing or asking)
    share.disabled = not client or not client.can_begin_run()
    share.text = _copy("Share another run", "Compartir otra partida") if sharing else _copy("Share and play", "Compartir y jugar")
    %Back.visible = not _choosing or sharing
    %ShowID.visible = retained
    %Export.visible = retained
    stop.visible = retained
    stop.text = _copy("Stop sharing and clear", "Dejar de compartir y borrar") if sharing else _copy("Clear local record", "Borrar registro local")
    if not retained and %Record.visible:
        _display("")
