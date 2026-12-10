from django import forms
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, gettext_noop

from .adapters import LEGACY_DEFAULT, descriptor
from .models import PlaytestBuild, PlaytestDecision, PlaytestRound, PlaytestRun

# Labels loaded from contracts/playtests/registry.json so makemessages extracts them.
_REGISTRY_STRINGS = (
    gettext_noop("Difficulty"),
    gettext_noop("First power"),
    gettext_noop("All"),
    gettext_noop("Easy"),
    gettext_noop("Normal"),
    gettext_noop("Hard"),
    gettext_noop("Unknown"),
    gettext_noop("Attempt"),
    gettext_noop("Swaps"),
    gettext_noop("Observation"),
    gettext_noop("Detail"),
)


class RoundFilterForm(forms.Form):
    tester = forms.UUIDField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, adapter=LEGACY_DEFAULT, **kwargs):
        super().__init__(*args, **kwargs)
        for field in descriptor(adapter).filter_fields:
            self.fields[field.name] = forms.ChoiceField(
                label=_(field.label),
                required=False,
                choices=[(value, _(label)) for value, label in field.choices],
            )


class BuildForm(forms.ModelForm):
    class Meta:
        model = PlaytestBuild
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .adapters import ADAPTERS

        if "adapter" in self.fields:
            self.fields["adapter"] = forms.ChoiceField(
                choices=[(name, adapter.label) for name, adapter in ADAPTERS.items()]
            )
        if "ruleset" in self.fields:
            self.fields["ruleset"] = forms.ChoiceField(
                choices=[
                    (rule, rule)
                    for rule in dict.fromkeys(rule for adapter in ADAPTERS.values() for rule in adapter.rulesets)
                ]
            )


class DecisionForm(forms.ModelForm):
    class Meta:
        model = PlaytestDecision
        fields = (
            "question",
            "evidence_summary",
            "evidence_run",
            "limitations",
            "decision",
            "follow_up_plan",
            "follow_up_build",
            "follow_up_round",
        )
        labels = {
            "question": gettext_lazy("Question"),
            "evidence_summary": gettext_lazy("Observed evidence"),
            "evidence_run": gettext_lazy("Reference run (optional)"),
            "limitations": gettext_lazy("Limitations"),
            "decision": gettext_lazy("Gameplay decision"),
            "follow_up_plan": gettext_lazy("How it will be verified"),
            "follow_up_build": gettext_lazy("Follow-up build (optional)"),
            "follow_up_round": gettext_lazy("Follow-up round (optional)"),
        }
        widgets = {
            field: forms.Textarea(attrs={"rows": 3})
            for field in ("evidence_summary", "limitations", "decision", "follow_up_plan")
        }

    def __init__(self, *args, round_, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.round = round_
        self.fields["question"].initial = round_.question
        self.fields["evidence_run"].queryset = (
            PlaytestRun.objects.visible_to(user).filter(round=round_, project_id=round_.build.project_id).order_by("pk")
        )
        self.fields["evidence_run"].label_from_instance = lambda run: _("Run #%(id)s") % {"id": run.pk}
        self.fields["follow_up_build"].queryset = PlaytestBuild.objects.filter(project_id=round_.build.project_id)
        self.fields["follow_up_round"].queryset = PlaytestRound.objects.filter(
            build__project_id=round_.build.project_id
        ).exclude(pk=round_.pk)
