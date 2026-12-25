import re

from django import forms
from django.core.validators import RegexValidator
from django.utils.translation import gettext_lazy as _

from .models import Passenger


def canonical_email(value):
    """Lower-case ASCII only, so two different addresses can never compare as equal
    (database case-insensitive matching folds some Unicode letters onto ASCII ones)."""
    if not value.isascii():
        raise forms.ValidationError(_("Please use an email address with English letters only."))
    return value.lower()


class PassengerForm(forms.Form):
    name = forms.CharField(
        label=_("Full name"),
        max_length=60,
        validators=[RegexValidator(r"^[A-Za-z][A-Za-z .'-]+$", _("Use English letters, as on the ID document."))],
    )
    age = forms.IntegerField(label=_("Age"), min_value=0, max_value=110)
    gender = forms.ChoiceField(label=_("Gender"), choices=Passenger.GENDERS)
    nationality = forms.ChoiceField(label=_("Nationality"), choices=Passenger.NATIONALITIES)
    id_type = forms.ChoiceField(label=_("ID to be carried"), choices=Passenger.ID_TYPES)
    id_number = forms.CharField(
        label=_("ID number"),
        max_length=30,
        required=False,
        # Letters and digits first: the manifest is opened in spreadsheets, where a cell starting = + - @ is a formula.
        validators=[RegexValidator(r"^[A-Za-z0-9][A-Za-z0-9/ -]*$", _("Use only letters, numbers, spaces, / and -."))],
    )

    def clean(self):
        d = super().clean()
        allowed = {"IN": ("passport", "voter"), "NP": ("passport", "citizenship"), "XX": ("passport",)}
        if d.get("nationality") and d.get("id_type") not in allowed[d["nationality"]]:
            self.add_error("id_type", _("This ID is not accepted at the border for this nationality."))
        if d.get("age", 0) >= 18 and not d.get("id_number"):
            self.add_error("id_number", _("Required for adults."))
        return d


class ContactForm(forms.Form):
    email = forms.EmailField(label=_("Email (your ticket is sent here)"))
    phone = forms.CharField(
        label=_("Mobile number with country code"),
        max_length=20,
        widget=forms.TextInput(attrs={"type": "tel", "placeholder": "+91 98765 43210 / +977 98412 34567"}),
    )

    def __init__(self, *args, email_required=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].required = email_required

    def clean_email(self):
        return canonical_email(self.cleaned_data["email"])

    def clean_phone(self):
        phone = re.sub(r"[\s()-]", "", self.cleaned_data["phone"])
        if not re.fullmatch(r"\+\d{8,15}", phone):
            raise forms.ValidationError(_("Start with the country code, for example +91 or +977."))
        return phone
