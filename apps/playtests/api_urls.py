from django.urls import path

from .receiver import batches

app_name = "playtest_api"
urlpatterns = [path("batches/", batches, name="batches")]
