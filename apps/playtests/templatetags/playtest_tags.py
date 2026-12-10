from django import template

from apps.playtests.reporting import ACTIONS, DIFFICULTIES, DOCTRINES, OUTCOMES, PHASES, REGIONS

register = template.Library()


@register.filter
def duration(value):
    if value is None:
        return "Sin datos"
    milliseconds = round(value)
    if milliseconds < 1000:
        return f"{milliseconds} ms"
    if milliseconds < 60000:
        return f"{milliseconds / 1000:.1f} s".replace(".", ",")
    seconds = milliseconds // 1000
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours} h {minutes:02d} min {seconds:02d} s" if hours else f"{minutes} min {seconds:02d} s"


@register.filter
def difficulty(value):
    return DIFFICULTIES.get(value, "Desconocida")


@register.filter
def region(value):
    return REGIONS.get(value, "Desconocida")


@register.filter
def action(value):
    if value and value.startswith("doctrine:"):
        return "Doctrina: " + DOCTRINES.get(value[9:], value[9:])
    if value and value.startswith("talent:"):
        return "Talento: " + value[7:]
    return "Rito final" if value == "awakening" else ACTIONS.get(value, "Desconocido")


@register.filter
def doctrine(value):
    return DOCTRINES.get(value, "Sin elección observada")


@register.filter
def outcome(value):
    return OUTCOMES.get(value, value)


@register.filter
def phase(value):
    return PHASES.get(value, "Final")


@register.filter
def event_title(value):
    kind, data = value["type"], value["data"]
    if kind == "action_performed": return action(data["action"]) + " · " + region(data["region"])
    if kind == "starting_region_selected": return "Región inicial · " + region(data["region"])
    if kind == "talent_taken": return "Talento · " + data["talent"] + " · " + data["branch"]
    if kind == "capstone_invoked": return "Remate invocado · " + data["talent"]
    if kind == "rite_month": return f'Mes del rito · {data["progress"]} / {data["required"]} · ' + ("Avanza" if data["advancing"] else "Detenido")
    if kind == "doctrine_selected": return "Doctrina · " + doctrine(data["doctrine"])
    if kind == "threat_spawned": return "Aparece amenaza · " + region(data["region"]) + " · " + data["kind"]
    if kind == "threat_resolved": return "Amenaza resuelta · " + region(data["region"]) + " · " + {"counter": "Obstruida", "scatter": "Dispersada", "silence": "Silenciada", "offering": "Ofrenda", "forgotten": "Olvidada", "ignored": "Ignorada"}[data["response"]]
    if kind == "month_snapshot": return "Foto anual · awareness " + str(round(data["awareness"], 2))
    if kind == "speed_changed": return f'Cambio de velocidad · {data["previous"]} → {data["new"]}'
    if kind == "run_finished": return "Cierre voluntario" if data["reason"] == "conceded" else outcome(data["outcome"])
    if kind == "run_abandoned": return "Abandono explícito · " + ("Nueva partida" if data["reason"] == "replaced_by_new_run" else "Retiro del juego")
    if kind == "capture_gap": return "Cobertura incompleta · " + {"queue_full": "Cola llena", "unknown_time": "Tiempo desconocido", "storage_unavailable": "Sin almacenamiento", "session_conflict": "Conflicto de sesión", "expired_queue": "Cola vencida"}.get(data["reason"], data["reason"])
    if kind == "checkpoint_reached": return "Tutorial completado" if data["checkpoint"] == "tutorial_completed" else "Primer sitio preparado · " + region(data.get("region"))
    if kind == "session_started": return "Sesión · " + {"new": "Inicio", "partial": "Captura parcial", "resume": "Reanudación"}.get(data.get("mode"), "Inicio")
    return {"run_started": "Inicio de partida", "capture_started": "Inicio de captura parcial", "awakening_started": "Inicio del rito final", "phase_changed": "Inicio de alineación", "time_checkpoint": "Checkpoint de tiempo"}.get(kind, kind)


@register.filter
def round_state(value):
    return {"draft": "Borrador", "open": "Abierta", "closed": "Cerrada"}.get(value, value)


@register.filter
def lane_event_label(value):
    from apps.playtests.adapters.laneheroes import TITLES
    return TITLES.get(value, value)


@register.filter
def lane_event_title(value):
    title = lane_event_label(value["type"])
    data = value["data"]
    if "wave" in data: title += " · Oleada " + str(data["wave"])
    if value["type"] == "ultimate_used" and data["targets"] == 0: title += " · Sin objetivo"
    if value["type"] == "equipment_changed" and data["guided"]: title += " · Equipamiento guiado"
    return title


@register.filter
def lane_detail(value):
    import json
    return json.dumps(value, ensure_ascii=False, indent=2)


@register.filter
def lane_phase(value):
    return {"preparation": "Preparación", "battle": "Combate", "ended": "Final"}.get(value, "Desconocida")
