"""Access-scoped lookups shared by the review UI and the configuration JSON views."""

from django.shortcuts import get_object_or_404

from .models import PlaytestProject, PlaytestRound, PlaytestRun


def project_for(user, pk):
    """The playtest project ``user`` may see, or 404."""
    return get_object_or_404(
        PlaytestProject.objects.visible_to(user).select_related("project__studio"),
        pk=pk,
    )


def lab_rounds(lab):
    return PlaytestRound.objects.filter(build__project=lab).select_related("build__project")


def lab_runs(user, lab):
    return PlaytestRun.objects.visible_to(user).filter(project=lab)
