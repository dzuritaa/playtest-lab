from django.urls import path

from . import comparison, distribution, editor, review, setup_views, views

app_name = "playtests"
urlpatterns = [
    path("", review.index, name="index"),
    path("labels/<uuid:round_id>/", setup_views.label_page, name="label"),
    path("labels/<uuid:round_id>/label.json", setup_views.label_json, name="label_json"),
    path("setup/games/new/", setup_views.new_game, name="new_game"),
    path("setup/projects/<uuid:project_id>/builds/new/", setup_views.new_build, name="new_build"),
    path(
        "setup/projects/<uuid:project_id>/builds/<uuid:build_id>/rounds/new/", setup_views.new_round, name="new_round"
    ),
    path("setup/projects/<uuid:project_id>/rounds/<uuid:round_id>/", setup_views.connect, name="connect"),
    path(
        "setup/projects/<uuid:project_id>/rounds/<uuid:round_id>/config/",
        setup_views.client_config,
        name="client_config",
    ),
    path(
        "setup/projects/<uuid:project_id>/rounds/<uuid:round_id>/distribution/",
        distribution.manage,
        name="distribution",
    ),
    path("setup/projects/<uuid:project_id>/editor/", editor.pair, name="pair"),
    path("review/projects/<uuid:project_id>/rounds/<uuid:round_id>/compare/", comparison.compare, name="compare"),
    path("operations/", review.operations, name="operations"),
    path("review/projects/<uuid:project_id>/", review.project, name="review_project"),
    path("review/projects/<uuid:project_id>/rounds/<uuid:round_id>/", review.round_detail, name="review_round"),
    path(
        "review/projects/<uuid:project_id>/rounds/<uuid:round_id>/decisions/<int:decision_id>/edit/",
        review.edit_decision,
        name="edit_decision",
    ),
    path("review/projects/<uuid:project_id>/rounds/<uuid:round_id>/export/", review.round_export, name="round_export"),
    path(
        "review/projects/<uuid:project_id>/rounds/<uuid:round_id>/aggregates/",
        review.round_aggregates,
        name="round_aggregates",
    ),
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
