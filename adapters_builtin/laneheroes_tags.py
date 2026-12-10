"""Lane Heroes review filters, loaded through ``templatetags/adapter_tags`` (``TEMPLATE_LIBRARY``)."""

from django import template
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

register = template.Library()

TITLES = {
    "run_started": gettext_lazy("Preparation started"),
    "capture_started": gettext_lazy("Partial capture"),
    "session_started": gettext_lazy("Session started"),
    "equipment_changed": gettext_lazy("Equipment changed"),
    "battle_started": gettext_lazy("Battle started"),
    "wave_started": gettext_lazy("Wave started"),
    "wave_finished": gettext_lazy("Wave cleared"),
    "swap_performed": gettext_lazy("Lanes swapped"),
    "swap_rejected": gettext_lazy("Swap rejected"),
    "ultimate_used": gettext_lazy("Ultimate used"),
    "hero_fallen": gettext_lazy("Hero fallen"),
    "reward_granted": gettext_lazy("Talisman earned"),
    "run_finished": gettext_lazy("Battle finished"),
    "run_abandoned": gettext_lazy("Explicit abandon"),
    "capture_gap": gettext_lazy("Incomplete coverage"),
    "time_checkpoint": gettext_lazy("Time checkpoint"),
}


@register.filter
def lane_event_label(value):
    return TITLES.get(value, value)


@register.filter
def lane_event_title(value):
    title = str(lane_event_label(value["type"]))
    data = value["data"]
    if "wave" in data:
        title += " · " + _("Wave %(wave)s") % {"wave": data["wave"]}
    if value["type"] == "ultimate_used" and data["targets"] == 0:
        title += " · " + _("No target")
    if value["type"] == "equipment_changed" and data["guided"]:
        title += " · " + _("Guided equip")
    return title


@register.filter
def lane_phase(value):
    return {
        "preparation": _("Preparation"),
        "battle": _("Battle"),
        "ended": _("Ended"),
    }.get(value, _("Unknown"))


@register.filter
def lane_outcome(value):
    return {
        "won": _("Victory"),
        "lost": _("Defeat"),
        "abandoned": _("Explicit abandon"),
        "unfinished": _("No confirmed ending"),
    }.get(value, value)
