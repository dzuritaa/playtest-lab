"""Minimal Studio and Game Project registry for standalone Playtest Lab deployments.

A studio only groups games. Access to telemetry comes from Playtest Lab memberships
and the operator permission, never from the registry.
"""

from django.db import models

from apps.core.models import TimeStampedModel

from .validators import prohibit_controls


class Studio(TimeStampedModel):
    name = models.CharField(max_length=160, validators=[prohibit_controls])
    slug = models.SlugField(max_length=80, unique=True)

    class Meta:
        ordering = ["name"]

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Project(TimeStampedModel):
    studio = models.ForeignKey(Studio, on_delete=models.PROTECT, related_name="projects")
    title = models.CharField(max_length=160, validators=[prohibit_controls])
    slug = models.SlugField(max_length=80)

    class Meta:
        ordering = ["title"]
        constraints = [
            models.UniqueConstraint(fields=["studio", "slug"], name="project_unique_studio_slug"),
        ]

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.title} ({self.studio.name})"
