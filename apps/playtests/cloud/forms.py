from django import forms
from django.contrib.auth.forms import BaseUserCreationForm
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.utils.translation import gettext_lazy as _

from apps.registry.validators import prohibit_controls


class SignupForm(forms.Form):
    email = forms.EmailField(
        max_length=150,
        validators=[UnicodeUsernameValidator()],
        label=_("Work email"),
        help_text=_("Your lowercase email address will be your username."),
    )


class StudioForm(BaseUserCreationForm):
    code = forms.CharField(
        label=_("Verification code"),
        max_length=32,
        widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "spellcheck": "false"}),
    )
    studio_name = forms.CharField(max_length=160, validators=[prohibit_controls], label=_("Studio name"))
    title = forms.CharField(max_length=160, validators=[prohibit_controls], label=_("First game title"))
    field_order = ["code", "studio_name", "title", "password1", "password2"]

    class Meta(BaseUserCreationForm.Meta):
        fields = ()
