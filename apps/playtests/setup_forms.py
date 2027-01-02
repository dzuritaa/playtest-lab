"""Native forms for standard telemetry; configuration never imports user code."""

import re
from typing import Any

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.registry.models import Studio
from apps.registry.validators import prohibit_controls
from playtest_lab.definitions import DEFAULT_DEFINITION, validate_definition

IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
IDENTIFIER_ERROR = _("Use lowercase letters, numbers and underscores, starting with a letter (for example: level_1).")


class GameTitleForm(forms.Form):
    title = forms.CharField(max_length=160, validators=[prohibit_controls], label=_("Game title"))


class GameForm(GameTitleForm):
    studio = forms.ModelChoiceField(Studio.objects.all(), required=False, label=_("Existing studio"))
    studio_name = forms.CharField(
        max_length=160, required=False, validators=[prohibit_controls], label=_("Or create a studio")
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not Studio.objects.exists():
            del self.fields["studio"]
            self.fields["studio_name"].label = _("Studio name (optional)")
            self.fields["studio_name"].help_text = _("Leave blank to use the game title as the studio name.")

    def clean(self):
        data = super().clean()
        if "studio" not in self.fields:
            data["studio_name"] = data.get("studio_name") or data.get("title")
        elif bool(data.get("studio")) == bool(data.get("studio_name")):
            raise forms.ValidationError(_("Choose a studio or enter a new studio name."))
        return data


class StandardBuildForm(forms.Form):
    label = forms.CharField(max_length=120, label=_("Build label"))
    source_revision = forms.CharField(
        required=False,
        max_length=128,
        label=_("Commit or export identifier"),
        help_text=_("Optional. Leave blank to use the build label."),
    )
    release_notes = forms.CharField(
        max_length=4000, required=False, widget=forms.Textarea(attrs={"rows": 3}), label=_("Build changes")
    )
    checkpoints = forms.CharField(
        required=False,
        max_length=1600,
        widget=forms.Textarea(attrs={"rows": 4}),
        label=_("Checkpoints"),
        help_text=_(
            "One identifier per line, in the intended order. Use lowercase letters, numbers and underscores; start with a letter."
        ),
        initial="\n".join(DEFAULT_DEFINITION["checkpoints"]),
    )

    def clean_source_revision(self):
        return self.cleaned_data["source_revision"] or self.cleaned_data.get("label", "")

    def clean_checkpoints(self):
        raw = self.cleaned_data.get("checkpoints", "")
        names = [line.strip() for line in raw.splitlines() if line.strip()]
        if len(names) > 32:
            raise forms.ValidationError(_("Use at most 32 checkpoints."))
        seen = set()
        for name in names:
            if not IDENTIFIER_RE.match(name):
                raise forms.ValidationError(
                    _(
                        "Invalid checkpoint '%(name)s'. Start with a lowercase letter and use only lowercase letters, numbers and underscores (for example: level_1)."
                    )
                    % {"name": name[:48]}
                )
            if name in seen:
                raise forms.ValidationError(_("Duplicate checkpoint '%(name)s'.") % {"name": name})
            seen.add(name)
        return "\n".join(names)


class EventFieldForm(forms.Form):
    event = forms.RegexField(
        r"^[a-z][a-z0-9_]{0,47}$",
        max_length=48,
        required=False,
        label=_("Event name"),
        error_messages={"invalid": IDENTIFIER_ERROR},
    )
    field = forms.RegexField(
        r"^[a-z][a-z0-9_]{0,47}$",
        max_length=48,
        required=False,
        label=_("Property name"),
        error_messages={"invalid": IDENTIFIER_ERROR},
    )
    kind = forms.ChoiceField(
        choices=[
            ("boolean", _("Boolean")),
            ("integer", _("Integer")),
            ("number", _("Number")),
            ("enum", _("Predefined options")),
        ],
        label=_("Property type"),
    )
    minimum = forms.FloatField(min_value=-1e9, max_value=1e9, required=False, label=_("Minimum"))
    maximum = forms.FloatField(min_value=-1e9, max_value=1e9, required=False, label=_("Maximum"))
    choices = forms.CharField(max_length=800, required=False, label=_("Options, separated by commas"))

    def clean(self):
        data = super().clean()
        if not data.get("event") and data.get("field"):
            self.add_error("event", _("Enter an event name."))
        if data.get("event") and data.get("field"):
            kind = data.get("kind")
            if kind in ("number", "integer"):
                for name in ("minimum", "maximum"):
                    value = data.get(name)
                    if value is None:
                        self.add_error(name, _("Set both numeric bounds."))
                    elif kind == "integer" and not float(value).is_integer():
                        self.add_error(name, _("Use a whole number for integer bounds."))
                low, high = data.get("minimum"), data.get("maximum")
                if low is not None and high is not None and low > high:
                    self.add_error("maximum", _("Maximum must be greater than or equal to minimum."))
            elif kind == "enum":
                options = [value.strip() for value in (data.get("choices") or "").split(",") if value.strip()]
                if not options:
                    self.add_error("choices", _("Enter at least one option, separated by commas."))
                elif len(options) > 16:
                    self.add_error("choices", _("Use at most 16 options."))
                else:
                    seen = set()
                    for option in options:
                        if not IDENTIFIER_RE.match(option):
                            self.add_error(
                                "choices",
                                _(
                                    "Invalid option '%(name)s'. Start with a lowercase letter and use only lowercase letters, numbers and underscores."
                                )
                                % {"name": option[:48]},
                            )
                            break
                        if option in seen:
                            self.add_error("choices", _("Duplicate option '%(name)s'.") % {"name": option})
                            break
                        seen.add(option)
        return data


EventFieldFormSet = forms.formset_factory(EventFieldForm, extra=1, max_num=128, validate_max=True, absolute_max=128)


def definition_from_forms(form, fields):
    events: dict[str, list[dict[str, Any]]] = {}
    for row in fields.cleaned_data:
        if not row or not row.get("event"):
            continue
        properties = events.setdefault(row["event"], [])
        if not row["field"]:
            continue
        field = {"name": row["field"], "type": row["kind"]}
        if row["kind"] == "integer":
            field.update(min=int(row["minimum"]), max=int(row["maximum"]))
        elif row["kind"] == "number":
            field.update(min=row["minimum"], max=row["maximum"])
        elif row["kind"] == "enum":
            field["choices"] = [value.strip() for value in row["choices"].split(",") if value.strip()]
        properties.append(field)
    definition = {
        "version": 1,
        "checkpoints": form.cleaned_data["checkpoints"].split(),
        "events": [{"name": name, "fields": values} for name, values in events.items()],
    }
    return validate_definition(definition)


class StandardRoundForm(forms.Form):
    label = forms.CharField(max_length=120, label=_("Round label"))
    question = forms.CharField(max_length=2000, label=_("Design question"), widget=forms.Textarea(attrs={"rows": 2}))
    days = forms.IntegerField(min_value=1, max_value=30, initial=7, label=_("Days until scheduled close"))
    browser_origin = forms.URLField(required=False, label=_("HTTPS origin for Web builds (optional)"))
    human_playtest = forms.BooleanField(
        required=False,
        label=_("Create a round for human playtesters"),
        help_text=_("Leave unchecked for a synthetic test round. You cannot change the round type later."),
    )
    comments_enabled = forms.BooleanField(
        required=False,
        label=_("Store free-text comments"),
        help_text=_("Comments may contain personal details. This setting freezes when the round opens."),
    )

    def __init__(self, *args, max_participants=None, **kwargs):
        super().__init__(*args, **kwargs)
        if max_participants is not None:
            self.fields["participant_limit"] = forms.IntegerField(
                min_value=1,
                max_value=max_participants,
                initial=max_participants,
                label=_("Participant limit"),
                help_text=_("Each distinct tester ID sharing data counts once, even across multiple runs."),
            )
