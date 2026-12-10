from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from apps.playtests.health import healthz, readyz

urlpatterns = [
    path("", RedirectView.as_view(url="/playtests/", permanent=False), name="root"),
    path("healthz/", healthz, name="healthz"),
    path("readyz/", readyz, name="readyz"),
    path("admin/", admin.site.urls),
    path("accounts/", include("django.contrib.auth.urls")),
    path("api/playtests/v1/", include("apps.playtests.api_urls")),
    path("playtests/", include("apps.playtests.urls")),
]
