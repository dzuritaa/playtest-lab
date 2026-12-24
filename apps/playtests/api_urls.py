from django.urls import path

from . import remote
from .receiver import batches

app_name = "playtest_api"
urlpatterns = [
    path("batches/", batches, name="batches"),
    path("projects/<uuid:project_id>/rounds/", remote.rounds, name="rounds"),
    path("projects/<uuid:project_id>/rounds/<uuid:round_id>/probe/", remote.probe, name="probe"),
    path("projects/<uuid:project_id>/apply/", remote.apply, name="apply"),
    path(
        "projects/<uuid:project_id>/rounds/<uuid:round_id>/<str:action>/collection/",
        remote.collection,
        name="collection",
    ),
    path("projects/<uuid:project_id>/rounds/<uuid:round_id>/status/", remote.status, name="status"),
    path("projects/<uuid:project_id>/rounds/<uuid:round_id>/config/", remote.config, name="config"),
    path("projects/<uuid:project_id>/rounds/<uuid:round_id>/report/", remote.report, name="report"),
]
