from django.urls import path

from . import views

app_name = "cloud"
urlpatterns = [
    path("accounts/signup/", views.signup, name="signup"),
    path("accounts/signup/verify/", views.verify, name="verify"),
]
