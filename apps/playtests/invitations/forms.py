from urllib.parse import urlsplit

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.registry.validators import prohibit_controls

from .covers import INVALID, clean_cover
from .models import PlaytestInvitation


class InvitationForm(forms.ModelForm):
    artwork = forms.FileField(
        label=_("Cover image (optional)"),
        help_text=INVALID,
        widget=forms.FileInput(attrs={"accept": "image/png"}),
        required=False,
    )

    class Meta:
        model = PlaytestInvitation
        fields = ("goal", "minutes", "instructions", "external_url", "hosted")
        help_texts = {
            "external_url": _("Use an HTTPS page such as itch.io. Leave this blank for a hosted download."),
            "hosted": _("Anyone with this invitation can download the build while the round is open."),
        }
        widgets = {"instructions": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, has_download, **kwargs):
        super().__init__(*args, **kwargs)
        if not has_download:
            self.initial["hosted"] = False
            self.fields["hosted"].disabled = True

    def clean_artwork(self):
        file = self.cleaned_data["artwork"]
        return clean_cover(file) if file else b""

    def clean_instructions(self):
        text = self.cleaned_data["instructions"].replace("\r\n", "\n")
        prohibit_controls(text.replace("\n", ""))
        return text

    def clean_external_url(self):
        url = self.cleaned_data["external_url"]
        if url:
            prohibit_controls(url)
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.username is not None or "\\" in url:
                raise forms.ValidationError(_("Use an HTTPS link without credentials."))
        return url

    def clean(self):
        data = super().clean()
        if "external_url" in data and bool(data["external_url"]) == bool(data.get("hosted")):
            raise forms.ValidationError(_("Choose either an external game URL or the hosted build."))
        return data


class SurveyForm(forms.Form):
    enjoyment = forms.ChoiceField(
        label=_("How much did you enjoy the game?"),
        choices=[
            ("1", _("Not at all")),
            ("2", _("A little")),
            ("3", _("Somewhat")),
            ("4", _("A lot")),
            ("5", _("Very much")),
        ],
        widget=forms.RadioSelect,
    )
    obstacle = forms.ChoiceField(
        label=_("What got in your way most?"),
        choices=[
            ("none", _("Nothing")),
            ("goal", _("Unclear goal")),
            ("controls", _("Controls")),
            ("difficulty", _("Difficulty")),
            ("technical", _("Technical problems")),
            ("other", _("Something else")),
        ],
        widget=forms.RadioSelect,
    )
    consent = forms.BooleanField(
        label=_("I agree to add my answers to this round’s anonymous totals."),
        widget=forms.CheckboxInput(attrs={"value": "yes"}),
    )

    def clean_consent(self):
        if self.data.get("consent") != "yes":
            raise forms.ValidationError(_("Confirm that you agree to share your answers."))
        return True
