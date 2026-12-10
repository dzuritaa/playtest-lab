from django.db import models


class TimeStampedModel(models.Model):
    """Abstract base adding created_at and updated_at timestamps."""

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class MaintenanceHeartbeat(models.Model):
    """Records the last retention/purge maintenance run for readiness checks."""

    name = models.CharField(max_length=60, unique=True)
    last_run_at = models.DateTimeField()
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_failures = models.CharField(max_length=300, blank=True)

    def __str__(self):
        return self.name
