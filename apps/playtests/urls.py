from django.urls import path

from . import review, views

app_name = "playtests"
urlpatterns = [
    path("", review.index, name="index"),
    path("operations/", review.operations, name="operations"),
    path("review/projects/<uuid:project_id>/", review.project, name="review_project"),
    path("review/projects/<uuid:project_id>/rounds/<uuid:round_id>/", review.round_detail, name="review_round"),
    path("review/projects/<uuid:project_id>/rounds/<uuid:round_id>/export/", review.round_export, name="round_export"),
    path("review/projects/<uuid:project_id>/rounds/<uuid:round_id>/runs/<int:run_id>/", review.run_detail, name="run"),
    path(
        "review/projects/<uuid:project_id>/rounds/<uuid:round_id>/runs/<int:run_id>/export/",
        review.run_export,
        name="run_export",
    ),
    path("projects/", views.projects, name="projects"),
    path("projects/<uuid:project_id>/", views.project, name="project"),
    path("projects/<uuid:project_id>/builds/<uuid:build_id>/", views.build, name="build"),
    path("projects/<uuid:project_id>/rounds/<uuid:round_id>/", views.round_detail, name="round"),
    path("projects/<uuid:project_id>/export/", views.export, name="export"),
]
