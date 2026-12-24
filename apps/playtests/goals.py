"""Editable starter questions. Only the reviewed build definition is persisted."""

from django.utils.translation import gettext_lazy as _

from playtest_lab.definitions import DEFAULT_DEFINITION

GOALS = {
    "progress": {
        "question": _("How far do players get?"),
        "points": ["level_start", "midpoint", "boss", "exit"],
        "hint": _(
            "Mark each milestone on entry. Check gaps and ask players why they stopped before attributing a drop to difficulty."
        ),
    },
    "tutorial": {
        "question": _("Can players complete the tutorial?"),
        "points": DEFAULT_DEFINITION["checkpoints"],
        "hint": _(
            "Mark the first instruction, the first move and completion. Ask players to explain the controls afterward."
        ),
    },
    "difficulty": {
        "question": _("Which challenge do fewer runs complete?"),
        "points": ["challenge_a_start", "challenge_a_clear", "challenge_b_start", "challenge_b_clear"],
        "hint": _(
            "Mark the start and end of each challenge. Compare how many runs finished each challenge with how many reached it."
        ),
    },
    "time": {
        "question": _("How long does this section take?"),
        "points": ["section_enter", "section_exit"],
        "hint": _("Mark entry and exit in the same session. Check the median observed time and its sample size."),
    },
    "choice": {
        "question": _("Which path do players choose?"),
        "points": ["choice_offered", "path_a", "path_b"],
        "hint": _(
            "Mark the offer and the selected path. Use the first choice only if you want mutually exclusive counts."
        ),
    },
}
