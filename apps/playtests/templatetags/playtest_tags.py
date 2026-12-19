from django import template
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

register = template.Library()

_OUTCOMES = {
    "won": gettext_lazy("Victory"),
    "lost": gettext_lazy("Defeat"),
    "completed": gettext_lazy("Completed"),
    "failed": gettext_lazy("Failed"),
    "abandoned": gettext_lazy("Explicit abandon"),
    "unfinished": gettext_lazy("No confirmed ending"),
}


@register.filter
def duration(value):
    if not isinstance(value, (int, float)):
        return _("No data")
    milliseconds = round(value)
    if milliseconds < 1000:
        return f"{milliseconds} ms"
    if milliseconds < 60000:
        return f"{milliseconds / 1000:.1f} s"
    seconds = milliseconds // 1000
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours} h {minutes:02d} min {seconds:02d} s" if hours else f"{minutes} min {seconds:02d} s"


@register.filter
def round_state(value):
    return {"draft": _("Draft"), "open": _("Open"), "closed": _("Closed")}.get(value, value)


@register.filter
def outcome_label(value, fallback=""):
    label = _OUTCOMES.get(value)
    if label is not None:
        return label
    return fallback or value


@register.filter
def detail(value):
    import json

    return json.dumps(value, ensure_ascii=False, indent=2)


@register.filter
def canonical_number(value):
    from playtest_lab.label import canonical_bytes

    return canonical_bytes(value).decode("utf-8")
