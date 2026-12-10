from django import forms

from .adapters import LEGACY_DEFAULT, descriptor
from .models import PlaytestBuild, PlaytestDecision, PlaytestRound, PlaytestRun


class RoundFilterForm(forms.Form):
    tester = forms.UUIDField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, adapter=LEGACY_DEFAULT, **kwargs):
        super().__init__(*args, **kwargs)
        for field in descriptor(adapter).filter_fields:
            self.fields[field.name] = forms.ChoiceField(label=field.label, required=False, choices=field.choices)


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
            "question": "Pregunta",
            "evidence_summary": "Evidencia observada",
            "evidence_run": "Partida de referencia (opcional)",
            "limitations": "Limitaciones",
            "decision": "Decisión de gameplay",
            "follow_up_plan": "Cómo se comprobará",
            "follow_up_build": "Build de seguimiento (opcional)",
            "follow_up_round": "Ronda de seguimiento (opcional)",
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
        self.fields["evidence_run"].label_from_instance = lambda run: f"Partida #{run.pk}"
        self.fields["follow_up_build"].queryset = PlaytestBuild.objects.filter(project_id=round_.build.project_id)
        self.fields["follow_up_round"].queryset = PlaytestRound.objects.filter(
            build__project_id=round_.build.project_id
        ).exclude(pk=round_.pk)
