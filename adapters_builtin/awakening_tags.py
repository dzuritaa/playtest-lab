"""Awakening review filters, loaded through ``templatetags/adapter_tags`` (``TEMPLATE_LIBRARY``)."""

from django import template
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

register = template.Library()

PHASES = {
    "placing": gettext_lazy("Initial placement"),
    "playing": gettext_lazy("Expansion"),
    "alignment": gettext_lazy("Alignment"),
    "awakening": gettext_lazy("Final rite"),
}
DIFFICULTIES = {"easy": gettext_lazy("Easy"), "normal": gettext_lazy("Normal"), "hard": gettext_lazy("Hard")}
REGIONS = {
    "north_america": gettext_lazy("North America"),
    "latin_america": gettext_lazy("Latin America"),
    "europe": gettext_lazy("Europe"),
    "africa": gettext_lazy("Africa"),
    "middle_east": gettext_lazy("Middle East"),
    "south_asia": gettext_lazy("South Asia"),
    "east_asia": gettext_lazy("East Asia"),
    "oceania": gettext_lazy("Oceania"),
}
ACTIONS = {
    "recruit": gettext_lazy("Recruit"),
    "expand": gettext_lazy("Expand"),
    "sacrifice": gettext_lazy("Sacrifice"),
    "reveal": gettext_lazy("Reveal cult"),
    "hide": gettext_lazy("Hide cult"),
    "conceal": gettext_lazy("Conceal evidence"),
    "manifest": gettext_lazy("Manifest"),
    "prepare": gettext_lazy("Prepare site"),
    "counter": gettext_lazy("Counter threat"),
    "scatter": gettext_lazy("Scatter cell"),
    "silence": gettext_lazy("Silence witnesses"),
    "exploit": gettext_lazy("Exploit opportunity"),
    "convert": gettext_lazy("Convert figure"),
    "reveal_figure": gettext_lazy("Reveal figure"),
    "bury": gettext_lazy("Bury the record"),
    "restore": gettext_lazy("Restore the site"),
}
DOCTRINES = {
    "recruitment": gettext_lazy("Recruitment"),
    "infiltration": gettext_lazy("Infiltration"),
    "terror": gettext_lazy("Terror"),
}
OUTCOMES = {
    "won": gettext_lazy("Victory"),
    "lost": gettext_lazy("Defeat"),
    "abandoned": gettext_lazy("Explicit abandon"),
    "unfinished": gettext_lazy("No confirmed ending"),
}
THREAT_KINDS = {
    "investigation": gettext_lazy("Investigation"),
    "raid": gettext_lazy("Raid"),
    "occult": gettext_lazy("Occult threat"),
}
REASONS = {
    "awakened": gettext_lazy("Victory"),
    "world_awareness": gettext_lazy("Awareness"),
    "deadline": gettext_lazy("Deadline"),
    "contained": gettext_lazy("Counter-ritual completed"),
    "conceded": gettext_lazy("Voluntary concession"),
    "explicit_abandon": gettext_lazy("Explicit abandon"),
    "replaced_by_new_run": gettext_lazy("Replaced by another run"),
}
BLOCKERS = {
    "scattered": gettext_lazy("Scattered"),
    "unsupported": gettext_lazy("Unsupported"),
    "dormant": gettext_lazy("Dormant"),
    "destroyed": gettext_lazy("Destroyed"),
    "unprepared": gettext_lazy("Unprepared"),
}


@register.filter
def difficulty(value):
    return DIFFICULTIES.get(value, _("Unknown"))


@register.filter
def region(value):
    return REGIONS.get(value, _("Unknown"))


@register.filter
def action(value):
    if value and value.startswith("doctrine:"):
        return _("Doctrine: %(name)s") % {"name": DOCTRINES.get(value[9:], value[9:])}
    if value and value.startswith("talent:"):
        return _("Talent: %(name)s") % {"name": value[7:]}
    return _("Final rite") if value == "awakening" else ACTIONS.get(value, value or _("Unknown"))


@register.filter
def doctrine(value):
    return DOCTRINES.get(value, _("No observed choice"))


@register.filter
def outcome(value):
    return OUTCOMES.get(value, value)


@register.filter
def phase(value):
    return PHASES.get(value, _("Ended"))


@register.filter
def threat_kind(value):
    return THREAT_KINDS.get(value, value)


@register.filter
def reason_label(value):
    return REASONS.get(value, _("No confirmed ending"))


@register.filter
def branch_label(value):
    return {
        "congregation": _("Congregation"),
        "hidden_hand": _("Hidden hand"),
        "harbinger": _("Harbinger"),
    }.get(value, value)


@register.filter
def blocker_label(value):
    return BLOCKERS.get(value, value)


@register.filter
def choice_label(value, kind):
    if kind == "first_action":
        return action(value)
    tables = {
        "difficulty": DIFFICULTIES,
        "starting_region": REGIONS,
        "doctrine": DOCTRINES,
    }
    return tables.get(kind, {}).get(value, _("Unknown"))


@register.filter
def event_title(value):
    kind, data = value["type"], value["data"]
    if kind == "action_performed":
        return f"{action(data['action'])} · {region(data['region'])}"
    if kind == "starting_region_selected":
        return _("Starting region · %(region)s") % {"region": region(data["region"])}
    if kind == "talent_taken":
        return _("Talent · %(talent)s · %(branch)s") % {"talent": data["talent"], "branch": data["branch"]}
    if kind == "capstone_invoked":
        return _("Capstone invoked · %(talent)s") % {"talent": data["talent"]}
    if kind == "page_opened":
        return _("Page opened · %(page)s · %(region)s") % {"page": data["page"], "region": region(data["region"])}
    if kind == "rite_month":
        state = _("Advancing") if data["advancing"] else _("Halted")
        return _("Rite month · %(progress)s / %(required)s · %(state)s") % {
            "progress": data["progress"],
            "required": data["required"],
            "state": state,
        }
    if kind == "doctrine_selected":
        return _("Doctrine · %(doctrine)s") % {"doctrine": doctrine(data["doctrine"])}
    if kind == "threat_spawned":
        return _("Threat spawned · %(region)s · %(kind)s") % {
            "region": region(data["region"]),
            "kind": data["kind"],
        }
    if kind == "threat_resolved":
        responses = {
            "counter": _("Countered"),
            "scatter": _("Scattered"),
            "silence": _("Silenced"),
            "offering": _("Offering"),
            "forgotten": _("Forgotten"),
            "devour": _("Devoured"),
            "prophecy": _("Diverted"),
            "ignored": _("Ignored"),
        }
        return _("Threat resolved · %(region)s · %(response)s") % {
            "region": region(data["region"]),
            "response": responses[data["response"]],
        }
    if kind == "investigation_changed":
        return _("Occult knowledge %(knowledge)s · Active circles %(circles)s · Containment %(containment)s/48") % data
    if kind == "month_snapshot":
        return _("Annual snapshot · awareness %(awareness)s") % {"awareness": round(data["awareness"], 2)}
    if kind == "speed_changed":
        return _("Speed changed · %(previous)s → %(new)s") % {"previous": data["previous"], "new": data["new"]}
    if kind == "run_finished":
        if data["reason"] == "contained":
            return reason_label(data["reason"])
        return _("Voluntary concession") if data["reason"] == "conceded" else outcome(data["outcome"])
    if kind == "run_abandoned":
        reason_text = _("New run") if data["reason"] == "replaced_by_new_run" else _("Game exit")
        return _("Explicit abandon · %(reason)s") % {"reason": reason_text}
    if kind == "capture_gap":
        gap_reasons = {
            "queue_full": _("Queue full"),
            "unknown_time": _("Unknown time"),
            "storage_unavailable": _("Storage unavailable"),
            "session_conflict": _("Session conflict"),
            "expired_queue": _("Expired queue"),
        }
        return _("Incomplete coverage · %(reason)s") % {"reason": gap_reasons.get(data["reason"], data["reason"])}
    if kind == "checkpoint_reached":
        if data["checkpoint"] == "tutorial_completed":
            return _("Tutorial completed")
        return _("First site ready · %(region)s") % {"region": region(data.get("region"))}
    if kind == "session_started":
        modes = {"new": _("Start"), "partial": _("Partial capture"), "resume": _("Resume")}
        return _("Session · %(mode)s") % {"mode": modes.get(data.get("mode"), _("Start"))}
    return {
        "run_started": _("Run started"),
        "capture_started": _("Partial capture started"),
        "awakening_started": _("Final rite started"),
        "phase_changed": _("Alignment started"),
        "time_checkpoint": _("Time checkpoint"),
    }.get(kind, kind)
