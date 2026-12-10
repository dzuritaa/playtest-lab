from django import forms

from .models import PlaytestBuild, PlaytestDecision, PlaytestRound, PlaytestRun
from .reporting import DIFFICULTIES


class RoundFilterForm(forms.Form):
    difficulty = forms.ChoiceField(label="Dificultad", required=False, choices=[("", "Todas"), *DIFFICULTIES.items(), ("unknown", "Desconocida")])
    tester = forms.UUIDField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, adapter="awakening-1", **kwargs):
        super().__init__(*args, **kwargs)
        if adapter == "laneheroes-1":
            self.fields["difficulty"].choices = [("", "Todas")]
            self.fields["difficulty"].widget = forms.HiddenInput()


class DecisionForm(forms.ModelForm):
    class Meta:
        model = PlaytestDecision
        fields = ("question", "evidence_summary", "evidence_run", "limitations", "decision", "follow_up_plan", "follow_up_build", "follow_up_round")
        labels = {"question": "Pregunta", "evidence_summary": "Evidencia observada", "evidence_run": "Partida de referencia (opcional)",
                  "limitations": "Limitaciones", "decision": "Decisión de gameplay", "follow_up_plan": "Cómo se comprobará",
                  "follow_up_build": "Build de seguimiento (opcional)", "follow_up_round": "Ronda de seguimiento (opcional)"}
        widgets = {field: forms.Textarea(attrs={"rows": 3}) for field in ("evidence_summary", "limitations", "decision", "follow_up_plan")}

    def __init__(self, *args, round_, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.round = round_
        self.fields["question"].initial = round_.question
        self.fields["evidence_run"].queryset = PlaytestRun.objects.visible_to(user).filter(round=round_, project_id=round_.build.project_id).order_by("pk")
        self.fields["evidence_run"].label_from_instance = lambda run: f"Partida #{run.pk}"
        self.fields["follow_up_build"].queryset = PlaytestBuild.objects.filter(project_id=round_.build.project_id)
        self.fields["follow_up_round"].queryset = PlaytestRound.objects.filter(build__project_id=round_.build.project_id).exclude(pk=round_.pk)
