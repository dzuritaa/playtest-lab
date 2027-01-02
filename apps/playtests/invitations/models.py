"""One replaceable invitation and anonymous option totals per round."""

import uuid

from django.core.signing import BadSignature, Signer
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.registry.validators import prohibit_controls

SURVEY_QUESTIONS = (
    (
        "enjoyment",
        _("How much did you enjoy the game?"),
        (
            ("1", _("Not at all")),
            ("2", _("A little")),
            ("3", _("Somewhat")),
            ("4", _("A lot")),
            ("5", _("Very much")),
        ),
    ),
    (
        "obstacle",
        _("What got in your way most?"),
        (
            ("none", _("Nothing")),
            ("goal", _("Unclear goal")),
            ("controls", _("Controls")),
            ("difficulty", _("Difficulty")),
            ("technical", _("Technical problems")),
            ("other", _("Something else")),
        ),
    ),
)
SURVEY_FIELDS = {name: (label, choices) for name, label, choices in SURVEY_QUESTIONS}
QUESTIONS = tuple(name for name, _, _ in SURVEY_QUESTIONS)


def _signer():
    return Signer(salt="playtests.invitation", sep=".")


class PlaytestInvitation(models.Model):
    round = models.OneToOneField("playtests.PlaytestRound", on_delete=models.CASCADE, related_name="invitation")
    link_key = models.UUIDField(unique=True, null=True, editable=False)
    goal = models.CharField(_("Goal for players"), max_length=240, validators=[prohibit_controls])
    minutes = models.PositiveSmallIntegerField(
        _("Estimated minutes"), validators=[MinValueValidator(1), MaxValueValidator(240)]
    )
    instructions = models.TextField(_("How to play"), max_length=1500)
    external_url = models.URLField(_("External game URL"), max_length=500, blank=True)
    hosted = models.BooleanField(_("Share the hosted build"), default=False)
    cover = models.BinaryField(blank=True, default=bytes)
    totals = models.JSONField(default=dict, blank=True, editable=False)

    class Meta:
        app_label = "playtests"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(hosted=True, external_url="")
                | (models.Q(hosted=False) & ~models.Q(external_url="")),
                name="playtest_one_invitation_destination",
            )
        ]

    @property
    def token(self):
        return _signer().sign(self.link_key.hex) if self.link_key else None

    @staticmethod
    def key_for(token):
        try:
            return uuid.UUID(hex=_signer().unsign(token))
        except (ValueError, BadSignature):
            return None

    @property
    def response_count(self):
        return sum(self.totals.get("enjoyment", {}).values())

    @property
    def results(self):
        for name, label, choices in SURVEY_QUESTIONS:
            yield label, [(choice_label, self.totals.get(name, {}).get(value, 0)) for value, choice_label in choices]
