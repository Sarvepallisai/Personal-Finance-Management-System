import uuid

from django import forms
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.sms import send_sms_simulated

from . import throttle
from .identifiers import normalize_email, normalize_mobile, parse_identifier
from .models import Profile

User = get_user_model()


class PFFormMixin:
    # Applies the PFMS input style and marks invalid fields.
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control pf-input"

    def full_clean(self):
        super().full_clean()
        for name in self.errors:
            if name in self.fields:
                self.fields[name].widget.attrs["class"] += " is-invalid"


class RegistrationForm(PFFormMixin, forms.Form):
    full_name = forms.CharField(
        label=_("Full name"), max_length=100,
        widget=forms.TextInput(attrs={"autocomplete": "name", "autofocus": True}),
    )
    email = forms.EmailField(
        label=_("Email address"), required=False, max_length=254,
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
    )
    mobile = forms.CharField(
        label=_("Mobile number"), required=False, max_length=20,
        widget=forms.TextInput(attrs={"autocomplete": "tel", "inputmode": "tel", "placeholder": "98765 43210"}),
    )
    password1 = forms.CharField(
        label=_("Password"), strip=False,
        help_text=_("Use at least 8 characters. Avoid common or all-number passwords."),
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    password2 = forms.CharField(
        label=_("Confirm password"), strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean_full_name(self):
        name = " ".join(self.cleaned_data["full_name"].split())
        if len(name) < 2:
            raise ValidationError(_("Please enter your full name."))
        return name

    def clean_email(self):
        try:
            value = normalize_email(self.cleaned_data.get("email"))
        except ValidationError:
            raise ValidationError(_("Enter a valid email address."))
        if value and Profile.objects.filter(email_normalized=value).exists():
            raise ValidationError(_("An account with this email already exists."))
        return value

    def clean_mobile(self):
        value = normalize_mobile(self.cleaned_data.get("mobile"))
        if value and Profile.objects.filter(mobile=value).exists():
            raise ValidationError(_("An account with this mobile number already exists."))
        return value

    def clean(self):
        cleaned = super().clean()
        email, mobile = cleaned.get("email"), cleaned.get("mobile")
        if not email and not mobile and not self.has_error("email") and not self.has_error("mobile"):
            raise ValidationError(_("Enter an email address or a mobile number."))
        p1, p2 = cleaned.get("password1"), cleaned.get("password2")
        if p1 and p2:
            if p1 != p2:
                self.add_error("password2", _("The two passwords do not match."))
            else:
                candidate = User(first_name=cleaned.get("full_name", ""), email=email or "")
                try:
                    validate_password(p1, user=candidate)
                except ValidationError as exc:
                    self.add_error("password1", exc)
        return cleaned

    def save(self, language="en"):
        data = self.cleaned_data
        with transaction.atomic():
            user = User(username=uuid.uuid4().hex, first_name=data["full_name"][:150], email=data.get("email") or "")
            user.set_password(data["password1"])
            user.save()
            Profile.objects.create(
                user=user, email_normalized=data.get("email"), mobile=data.get("mobile"), language=language,
            )
        return user


class LoginForm(PFFormMixin, forms.Form):
    identifier = forms.CharField(
        label=_("Email or mobile number"), max_length=254,
        widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True}),
    )
    password = forms.CharField(
        label=_("Password"), strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self.user = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        identifier, password = cleaned.get("identifier"), cleaned.get("password")
        if identifier and password:
            if throttle.is_blocked(identifier, self.request):
                raise ValidationError(
                    _("Too many failed attempts. Please wait 15 minutes and try again."), code="throttled",
                )
            user = authenticate(self.request, username=identifier, password=password)
            if user is None:
                throttle.register_failure(identifier, self.request)
                raise ValidationError(
                    _("The email, mobile number or password is incorrect."), code="invalid_login",
                )
            throttle.clear(identifier, self.request)
            self.user = user
        return cleaned


class ForgotPasswordForm(PFFormMixin, forms.Form):
    identifier = forms.CharField(
        label=_("Email or mobile number"), max_length=254,
        widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True}),
    )

    def save(self, request):
        # Always silent: the caller shows the same message whether or not an account exists.
        try:
            kind, value = parse_identifier(self.cleaned_data["identifier"])
        except ValidationError:
            return
        lookup = {"email_normalized": value} if kind == "email" else {"mobile": value}
        profile = Profile.objects.select_related("user").filter(**lookup).first()
        if profile is None or not profile.user.is_active:
            return
        user = profile.user
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        link = request.build_absolute_uri(
            reverse("accounts:password_reset_confirm", kwargs={"uidb64": uid, "token": token})
        )
        if kind == "email":
            subject = gettext("Reset your PFMS password")
            body = gettext(
                "Hello %(name)s,\n\nUse this link to choose a new password for your PFMS account:\n"
                "%(link)s\n\nThis link works for 24 hours. If you did not ask for it, you can ignore this message."
            ) % {"name": user.first_name or "", "link": link}
            send_mail(subject, body, None, [value])
        else:
            send_sms_simulated(value, gettext("PFMS: reset your password using this link: %(link)s") % {"link": link})


class PFSetPasswordForm(PFFormMixin, SetPasswordForm):
    pass
