from django import template

register = template.Library()


@register.filter
def lane_event_label(value):
    from apps.playtests.adapters.laneheroes import TITLES

    return TITLES.get(value, value)


@register.filter
def lane_event_title(value):
    title = lane_event_label(value["type"])
    data = value["data"]
    if "wave" in data:
        title += " · Oleada " + str(data["wave"])
    if value["type"] == "ultimate_used" and data["targets"] == 0:
        title += " · Sin objetivo"
    if value["type"] == "equipment_changed" and data["guided"]:
        title += " · Equipamiento guiado"
    return title


@register.filter
def lane_phase(value):
    return {"preparation": "Preparación", "battle": "Combate", "ended": "Final"}.get(value, "Desconocida")


@register.filter
def lane_outcome(value):
    return {
        "won": "Victoria",
        "lost": "Derrota",
        "abandoned": "Abandono explícito",
        "unfinished": "Sin final confirmado",
    }.get(value, value)
