from django import forms
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from .adapters import LEGACY_DEFAULT, descriptor
from .models import PlaytestBuild, PlaytestDecision, PlaytestRound, PlaytestRun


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

        available = {
            name: adapter
            for name, adapter in ADAPTERS.items()
            if adapter.status == "active" or (not self.instance._state.adding and name == self.instance.adapter)
        }
        if "adapter" in self.fields:
            self.fields["adapter"] = forms.ChoiceField(
                choices=[(name, _(adapter.label)) for name, adapter in available.items()]
            )
        if "ruleset" in self.fields:
            self.fields["ruleset"] = forms.ChoiceField(
                choices=[
                    (rule, rule)
                    for rule in dict.fromkeys(rule for adapter in available.values() for rule in adapter.rulesets)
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
        if not self.instance.pk:
            self.fields["question"].initial = round_.question
        self.evidence_runs = PlaytestRun.objects.visible_to(user).filter(
            round=round_, project_id=round_.build.project_id
        )
        if self.instance.pk and self.instance.evidence_run_id:
            if not self.evidence_runs.filter(pk=self.instance.evidence_run_id).exists():
                self.initial["evidence_run"] = None
        self.fields["evidence_run"] = forms.IntegerField(
            required=False,
            min_value=1,
            label=self.Meta.labels["evidence_run"],
            widget=forms.NumberInput(attrs={"inputmode": "numeric"}),
        )
        # Both option labels include the game and studio via the models' __str__.
        self.fields["follow_up_build"].queryset = (
            PlaytestBuild.objects.filter(project_id=round_.build.project_id)
            .select_related("project__project__studio")
            .only("label", "project__project__title", "project__project__studio__name")
        )
        self.fields["follow_up_round"].queryset = (
            PlaytestRound.objects.filter(build__project_id=round_.build.project_id)
            .exclude(pk=round_.pk)
            .select_related("build__project__project__studio")
            .only("label", "build__label", "build__project__project__title", "build__project__project__studio__name")
        )

    def clean_evidence_run(self):
        pk = self.cleaned_data["evidence_run"]
        if pk is None:
            return None
        run = self.evidence_runs.filter(pk=pk).first()
        if run is None:
            raise forms.ValidationError(_("Choose an unexpired run from this round."))
        return run
