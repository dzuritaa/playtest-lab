"""Minimal Studio and Game Project registry for standalone Playtest Lab deployments."""

from django.conf import settings
from django.db import models

from apps.core.models import TimeStampedModel


class Studio(TimeStampedModel):
    name = models.CharField(max_length=160)
    slug = models.SlugField(max_length=80, unique=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="owned_studios",
        null=True,
        blank=True,
    )
    members = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name="studios",
        blank=True,
    )

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Project(TimeStampedModel):
    studio = models.ForeignKey(Studio, on_delete=models.PROTECT, related_name="projects")
    title = models.CharField(max_length=160)
    slug = models.SlugField(max_length=80)

    class Meta:
        ordering = ["title"]
        constraints = [
            models.UniqueConstraint(fields=["studio", "slug"], name="project_unique_studio_slug"),
        ]

    def __str__(self):
        return f"{self.title} ({self.studio.name})"
