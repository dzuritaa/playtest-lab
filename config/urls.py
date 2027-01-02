from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

from apps.playtests.health import healthz, readyz

urlpatterns = [
    path("", RedirectView.as_view(url="/playtests/", permanent=False), name="root"),
    path("healthz/", healthz, name="healthz"),
    path("readyz/", readyz, name="readyz"),
    path("admin/", admin.site.urls),
    path("i18n/", include("django.conf.urls.i18n")),
    # Register only non-email authentication routes; password reset requires a configured EMAIL_BACKEND.
    path("accounts/login/", auth_views.LoginView.as_view(), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("accounts/password_change/", auth_views.PasswordChangeView.as_view(), name="password_change"),
    path("accounts/password_change/done/", auth_views.PasswordChangeDoneView.as_view(), name="password_change_done"),
    path("api/playtests/v1/", include("apps.playtests.api_urls")),
    path("", include("apps.playtests.cloud.urls")),
    path("", include("apps.playtests.invitations.urls")),
    path("playtests/", include("apps.playtests.urls")),
]
