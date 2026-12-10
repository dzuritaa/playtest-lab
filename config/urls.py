from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("", include("apps.core.urls")),
    path("admin/", admin.site.urls),
    path("accounts/", include("django.contrib.auth.urls")),
    path("api/playtests/v1/", include("apps.playtests.api_urls")),
    path("playtests/", include("apps.playtests.urls")),
]
