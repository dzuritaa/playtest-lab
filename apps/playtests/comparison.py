"""Side-by-side snapshots preserve each build's denominator and sample bounds."""

from django import forms
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_safe

from .privacy import private
from .queries import lab_rounds, lab_runs, project_for
from .review import cached_cohort, draw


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
    summary = dict(cached_cohort(runs, round_))
    summary["completed"] = next((row["count"] for row in summary["outcomes"] if row["id"] == "completed"), 0)
    return summary


@private
@require_safe
def compare(request, project_id, round_id):
    lab = project_for(request.user, project_id)
    rounds = lab_rounds(lab).filter(build__adapter="standard-1")
    current = get_object_or_404(rounds.defer("label_canonical"), pk=round_id)
    other_rounds = rounds.filter(is_test=current.is_test).exclude(build=current.build)
    choice_list = list(other_rounds.defer("label_canonical", "build__telemetry_definition"))
    form = forms.Form(request.GET or None)
    field = ComparisonChoice(
        queryset=other_rounds.defer("label_canonical"),
        label=_("Round from another build"),
        empty_label=_("Choose a round"),
    )
    field.choices = [("", _("Choose a round")), *((obj.pk, field.label_from_instance(obj)) for obj in choice_list)]
    form.fields["other"] = field
    context = {"lab": lab, "round": current, "form": form, "has_choices": bool(choice_list)}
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
