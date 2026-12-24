"""Self-service provisioning only. Access always requires a project membership."""

from django.conf import settings
from django.db import models


class CloudStudio(models.Model):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    studio = models.OneToOneField("registry.Studio", on_delete=models.CASCADE)
