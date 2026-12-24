from django.urls import path

from . import views

app_name = "invitations"
urlpatterns = [
    path("playtests/setup/projects/<uuid:project_id>/rounds/<uuid:round_id>/invitation/", views.manage, name="manage"),
    path("jugar/<str:token>/", views.play, name="play"),
    path("jugar/<str:token>/cover.png", views.cover, name="cover"),
    path("jugar/<str:token>/download/", views.download, name="download"),
]
