"""Validation for single-line public game and studio names."""

from django.core.validators import RegexValidator
from django.utils.translation import gettext_lazy as _

from playtest_lab.text import CONTROL_PATTERN

prohibit_controls = RegexValidator(
    regex=CONTROL_PATTERN,
    inverse_match=True,
    message=_("Control and formatting characters are not allowed."),
    code="control_characters",
)
