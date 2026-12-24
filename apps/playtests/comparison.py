"""Side-by-side snapshots preserve each build's denominator and sample bounds."""

from django import forms
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_safe

from .cohorts import cohort
from .privacy import private
from .queries import lab_rounds, lab_runs, project_for
from .review import draw


class ComparisonChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.build.label} · {obj.label} ({obj.created_at:%Y-%m-%d})"


def snapshot(user, lab, round_):
    runs = (
        lab_runs(user, lab)
        .filter(round=round_)
        .select_related("tester", "round__build")
        .order_by("-first_received_at", "-pk")
    )
    summary = cohort(runs, "standard-1", checkpoints=round_.build.telemetry_definition["checkpoints"])
    summary["completed"] = next((row["count"] for row in summary["outcomes"] if row["id"] == "completed"), 0)
    return summary


@private
@require_safe
def compare(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    rounds = lab_rounds(lab).filter(build__adapter="standard-1")
    current = get_object_or_404(rounds, pk=round_id)
    choices = rounds.filter(is_test=current.is_test).exclude(build=current.build)
    form = forms.Form(request.GET or None)
    form.fields["other"] = ComparisonChoice(
        queryset=choices, label=_("Round from another build"), empty_label=_("Choose a round")
    )
    context = {"lab": lab, "round": current, "form": form, "has_choices": choices.exists()}
    if form.is_valid():
        other = form.cleaned_data["other"]
        left, right = (snapshot(request.user, lab, r) for r in (current, other))
        context.update(
            other=other,
            summaries=[left, right],
            same_definition=current.build.telemetry_definition == other.build.telemetry_definition,
        )
        baseline = {row["name"]: row["runs"] for row in right["checkpoints"]}
        context["common"] = [
            (row["name"], row["runs"], baseline[row["name"]]) for row in left["checkpoints"] if row["name"] in baseline
        ]
    return draw(request, "playtests/compare.html", context, status=400 if form.errors else 200)
