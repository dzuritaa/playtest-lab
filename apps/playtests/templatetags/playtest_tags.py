from django import template

register = template.Library()


@register.filter
def duration(value):
    if not isinstance(value, (int, float)):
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
def round_state(value):
    return {"draft": "Borrador", "open": "Abierta", "closed": "Cerrada"}.get(value, value)


@register.filter
def detail(value):
    import json

    return json.dumps(value, ensure_ascii=False, indent=2)
