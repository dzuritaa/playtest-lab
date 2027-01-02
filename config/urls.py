from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

from apps.playtests.cloud import views as cloud_views
from apps.playtests.health import healthz, readyz

urlpatterns = [
    path("", RedirectView.as_view(url="/playtests/", permanent=False), name="root"),
    path("healthz/", healthz, name="healthz"),
    path("readyz/", readyz, name="readyz"),
    path("admin/", admin.site.urls),
    path("i18n/", include("django.conf.urls.i18n")),
    path("accounts/login/", auth_views.LoginView.as_view(), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("accounts/password_change/", auth_views.PasswordChangeView.as_view(), name="password_change"),
    path("accounts/password_change/done/", auth_views.PasswordChangeDoneView.as_view(), name="password_change_done"),
    # Password reset is exposed only when self-service Cloud mode (with HTTPS + SMTP) is active.
    path("accounts/password_reset/", cloud_views.cloud_password_reset, name="password_reset"),
    path("accounts/password_reset/done/", cloud_views.cloud_password_reset_done, name="password_reset_done"),
    path("accounts/reset/<uidb64>/<token>/", cloud_views.cloud_password_reset_confirm, name="password_reset_confirm"),
    path("accounts/reset/done/", cloud_views.cloud_password_reset_complete, name="password_reset_complete"),
    path("api/playtests/v1/", include("apps.playtests.api_urls")),
    path("", include("apps.playtests.cloud.urls")),
    path("", include("apps.playtests.invitations.urls")),
    path("playtests/", include("apps.playtests.urls")),
]
