"""Self-service eligibility and provisioning, independent of operator access."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from ..models import PlaytestMembership
from ..origins import valid_origin
from .models import CloudStudio


def available(request):
    return (
        settings.PLAYTESTS_CLOUD_ENABLED
        and not settings.PLAYTESTS_LOCAL_ONLY
        and request.is_secure()
        and valid_origin(settings.PUBLIC_BASE_URL)
        and settings.PLAYTESTS_OPERATOR_CONTACT
        and settings.MAINTENANCE_MAX_AGE_MINUTES > 0
    )


def owned_studio(request):
    if not available(request):
        return None
    return CloudStudio.objects.filter(owner=request.user).select_related("studio").first()


@transaction.atomic
def create_owned_game(user, title, *, studio_name=None):
    from ..configuration import create_game

    if studio_name:
        lab = create_game(title, studio_name=studio_name)
        CloudStudio.objects.create(owner=user, studio=lab.project.studio)
    else:
        account = CloudStudio.objects.select_for_update().get(owner=user)
        if account.studio.projects.count() >= settings.PLAYTESTS_CLOUD_MAX_PROJECTS:
            raise ValidationError(_("Your studio has reached its game limit. Contact the operator."))
        lab = create_game(title, studio=account.studio)
    PlaytestMembership.objects.create(project=lab, user=user, role=PlaytestMembership.Role.MAINTAINER)
    return lab


def cloud_project(lab):
    return (
        settings.PLAYTESTS_CLOUD_ENABLED
        and not settings.PLAYTESTS_LOCAL_ONLY
        and CloudStudio.objects.filter(studio__projects__playtest_lab=lab).exists()
    )


def participant_limit(round_):
    # Explicit limits continue to apply if registration is subsequently switched off.
    cap = round_.participant_limit
    if settings.PLAYTESTS_CLOUD_ENABLED and cloud_project(round_.build.project):
        maximum = settings.PLAYTESTS_CLOUD_MAX_PARTICIPANTS
        return maximum if cap is None else min(cap, maximum)
    return cap
