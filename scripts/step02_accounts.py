"""PFMS Step 2: Accounts and Authentication. Safe to re-run."""
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path.cwd()
if not (ROOT / "manage.py").exists() or not (ROOT / "accounts").exists():
    sys.exit("Run from ~/Documents/PFMS after Step 1 (accounts app not found).")
settings_path = ROOT / "config/settings.py"
urls_path = ROOT / "config/urls.py"
if "# >>> PFMS FOUNDATION" not in settings_path.read_text():
    sys.exit("Step 1 settings block missing. Run Step 1 first.")

backup = ROOT / ".backups" / (time.strftime("%Y%m%d_%H%M%S") + "_step02")
backup.mkdir(parents=True)
for name in ["config/settings.py", "config/urls.py", "db.sqlite3"]:
    if (ROOT / name).exists():
        shutil.copy2(ROOT / name, backup / name.replace("/", "__"))
print(f"[ok] Backup in {backup.relative_to(ROOT)}")

FILES = {}

# ---------------------------------------------------------------- core
FILES["core/sms.py"] = r'''
from pathlib import Path

from django.conf import settings
from django.utils import timezone


def send_sms_simulated(mobile, message):
    # Local demonstration only: nothing is sent over any network.
    path = Path(settings.SMS_LOG_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"[{timezone.now().isoformat()}] TO {mobile}: {message}\n")
    print(f"\n[SIMULATED SMS] To {mobile}: {message}\n", flush=True)
    return True
'''

# ------------------------------------------------------------ accounts
FILES["accounts/identifiers.py"] = r'''
import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.translation import gettext_lazy as _

_MOBILE_RE = re.compile(r"^[6-9][0-9]{9}$")


def normalize_email(value):
    value = (value or "").strip().lower()
    if not value:
        return None
    validate_email(value)
    return value


def normalize_mobile(value):
    raw = (value or "").strip()
    if not raw:
        return None
    cleaned = re.sub(r"[\s\-().]", "", raw)
    if cleaned.startswith("+"):
        if not cleaned.startswith("+91"):
            raise ValidationError(_("Only Indian mobile numbers (+91) are supported."), code="invalid_mobile")
        digits = cleaned[3:]
    else:
        digits = cleaned
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
    if not _MOBILE_RE.match(digits):
        raise ValidationError(_("Enter a valid 10-digit Indian mobile number."), code="invalid_mobile")
    return "+91" + digits


def parse_identifier(value):
    # Returns ("email", value) or ("mobile", value). Raises ValidationError.
    value = (value or "").strip()
    if not value:
        raise ValidationError(_("This field is required."), code="required")
    if "@" in value:
        return "email", normalize_email(value)
    return "mobile", normalize_mobile(value)
'''

FILES["accounts/models.py"] = r'''
from django.conf import settings
from django.db import models
from django.db.models import Q

from .identifiers import normalize_email, normalize_mobile


class Profile(models.Model):
    LANGUAGE_CHOICES = [("en", "English"), ("te", "తెలుగు"), ("hi", "हिन्दी")]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    email_normalized = models.EmailField(max_length=254, null=True, blank=True, unique=True)
    mobile = models.CharField(max_length=13, null=True, blank=True, unique=True)
    language = models.CharField(max_length=2, choices=LANGUAGE_CHOICES, default="en")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(email_normalized__isnull=False) | Q(mobile__isnull=False),
                name="profile_has_email_or_mobile",
            ),
            models.CheckConstraint(
                condition=Q(email_normalized__isnull=True) | ~Q(email_normalized=""),
                name="profile_email_not_blank",
            ),
            models.CheckConstraint(
                condition=Q(mobile__isnull=True) | ~Q(mobile=""),
                name="profile_mobile_not_blank",
            ),
        ]

    def save(self, *args, **kwargs):
        # Blank values are stored as NULL so unique rules work in SQLite.
        self.email_normalized = normalize_email(self.email_normalized)
        self.mobile = normalize_mobile(self.mobile)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.email_normalized or self.mobile or f"Profile {self.pk}"
'''

FILES["accounts/admin.py"] = r'''
from django.contrib import admin

from .models import Profile


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "email_normalized", "mobile", "language", "created_at")
    search_fields = ("email_normalized", "mobile", "user__first_name")
    list_filter = ("language",)
'''

FILES["accounts/backends.py"] = r'''
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import ValidationError

from .identifiers import parse_identifier
from .models import Profile


class IdentifierBackend(ModelBackend):
    # Sign in with a normalized email or mobile number.
    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None or password is None:
            return None
        try:
            kind, value = parse_identifier(username)
        except ValidationError:
            get_user_model()().set_password(password)  # keep timing similar
            return None
        lookup = {"email_normalized": value} if kind == "email" else {"mobile": value}
        profile = Profile.objects.select_related("user").filter(**lookup).first()
        if profile is None:
            get_user_model()().set_password(password)
            return None
        user = profile.user
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
'''

FILES["accounts/throttle.py"] = r'''
import hashlib

from django.core.cache import cache
from django.core.exceptions import ValidationError

from .identifiers import parse_identifier

MAX_ATTEMPTS = 5
WINDOW_SECONDS = 15 * 60


def _key(identifier, request):
    try:
        kind, value = parse_identifier(identifier)
        canonical = f"{kind}:{value}"
    except ValidationError:
        canonical = (identifier or "").strip().lower()
    ip = (request.META.get("REMOTE_ADDR") if request is not None else None) or "unknown"
    digest = hashlib.sha256(f"{canonical}|{ip}".encode()).hexdigest()
    return f"pfms-login-fail:{digest}"


def is_blocked(identifier, request):
    return cache.get(_key(identifier, request), 0) >= MAX_ATTEMPTS


def register_failure(identifier, request):
    key = _key(identifier, request)
    cache.add(key, 0, WINDOW_SECONDS)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, WINDOW_SECONDS)


def clear(identifier, request):
    cache.delete(_key(identifier, request))
'''

FILES["accounts/forms.py"] = r'''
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
'''

FILES["accounts/views.py"] = r'''
from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth import views as auth_views
from django.db import IntegrityError
from django.shortcuts import redirect, render, resolve_url
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from django.views.generic import TemplateView

from .forms import ForgotPasswordForm, LoginForm, PFSetPasswordForm, RegistrationForm


def _current_language():
    code = (get_language() or "en")[:2]
    return code if code in dict(settings.LANGUAGES) else "en"


def _redirect_target(request, default):
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return resolve_url(default)


def _sync_language(request, response, user):
    # A language chosen in this browser wins and is saved to the profile.
    # With no choice made, the saved profile language is applied.
    profile = getattr(user, "profile", None)
    if profile is None:
        return
    cookie = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME)
    if cookie in dict(settings.LANGUAGES):
        if profile.language != cookie:
            profile.language = cookie
            profile.save(update_fields=["language", "updated_at"])
    else:
        response.set_cookie(
            settings.LANGUAGE_COOKIE_NAME, profile.language,
            max_age=settings.LANGUAGE_COOKIE_AGE, path=settings.LANGUAGE_COOKIE_PATH,
            samesite=settings.LANGUAGE_COOKIE_SAMESITE,
        )


@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def login_view(request):
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    form = LoginForm(request, request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.user)
        response = redirect(_redirect_target(request, settings.LOGIN_REDIRECT_URL))
        _sync_language(request, response, form.user)
        return response
    next_value = request.POST.get("next") or request.GET.get("next") or ""
    return render(request, "accounts/login.html", {"form": form, "next": next_value})


@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def register_view(request):
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    form = RegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            user = form.save(language=_current_language())
        except IntegrityError:
            form.add_error(None, _("An account with these details already exists."))
        else:
            login(request, user, backend="accounts.backends.IdentifierBackend")
            response = redirect(settings.LOGIN_REDIRECT_URL)
            _sync_language(request, response, user)
            return response
    return render(request, "accounts/register.html", {"form": form})


logout_view = auth_views.LogoutView.as_view()  # POST only (Django 5)


@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def forgot_password(request):
    form = ForgotPasswordForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save(request)
        return redirect("accounts:forgot_password_sent")
    return render(request, "accounts/forgot_password.html", {"form": form})


forgot_password_sent = TemplateView.as_view(template_name="accounts/forgot_password_sent.html")

password_reset_confirm = auth_views.PasswordResetConfirmView.as_view(
    template_name="accounts/password_reset_confirm.html",
    form_class=PFSetPasswordForm,
    success_url=reverse_lazy("accounts:password_reset_complete"),
)

password_reset_complete = TemplateView.as_view(template_name="accounts/password_reset_complete.html")
'''

FILES["accounts/urls.py"] = r'''
from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("register/", views.register_view, name="register"),
    path("logout/", views.logout_view, name="logout"),
    path("forgot-password/", views.forgot_password, name="forgot_password"),
    path("forgot-password/sent/", views.forgot_password_sent, name="forgot_password_sent"),
    path("reset/done/", views.password_reset_complete, name="password_reset_complete"),
    path("reset/<uidb64>/<token>/", views.password_reset_confirm, name="password_reset_confirm"),
]
'''

# ------------------------------------------------- temporary dashboard stub
FILES["reports/views.py"] = r'''
from django.contrib.auth.decorators import login_required
from django.shortcuts import render


@login_required
def dashboard(request):
    # TEMPORARY STUB (Step 2). The real dashboard replaces this in a later step.
    return render(request, "reports/dashboard_stub.html")
'''

FILES["reports/urls.py"] = r'''
from django.urls import path

from . import views

app_name = "reports"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
]
'''

# ------------------------------------------------------------- templates
FILES["templates/base_auth.html"] = r'''
{% load static i18n %}{% get_current_language as CURRENT_LANG %}<!doctype html>
<html lang="{{ CURRENT_LANG }}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{% block title %}PFMS{% endblock %} · PFMS</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=Noto+Sans+Telugu:wght@400;600;700&family=Noto+Sans+Devanagari:wght@400;600;700&display=swap" rel="stylesheet">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet">
  <link rel="stylesheet" href="{% static 'css/tokens.css' %}">
  <link rel="stylesheet" href="{% static 'css/app.css' %}">
</head>
<body>
  <main class="pf-auth-wrap">
    <div class="pf-auth-card">
      <div class="pf-brand">
        <div class="pf-brand-mark" aria-hidden="true">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/><path d="M9 16l2 2 4-4"/></svg>
        </div>
        <div>
          <div class="pf-brand-name">PFMS</div>
          <div class="pf-brand-tag">{% trans "Plan. Remind. Confirm." %}</div>
        </div>
      </div>
      {% block content %}{% endblock %}
    </div>
    {% include "accounts/_language_selector.html" %}
  </main>
  <script src="{% static 'js/auth.js' %}" defer></script>
</body>
</html>
'''

FILES["templates/accounts/_language_selector.html"] = r'''
{% load i18n %}{% get_current_language as CURRENT %}{% get_available_languages as LANGS %}
<form action="{% url 'set_language' %}" method="post" class="pf-lang" aria-label="{% trans 'Language' %}">
  {% csrf_token %}
  <input type="hidden" name="next" value="{{ request.get_full_path }}">
  {% for code, name in LANGS %}
    <button type="submit" name="language" value="{{ code }}" lang="{{ code }}"{% if code == CURRENT %} aria-current="true"{% endif %}>{{ name }}</button>
  {% endfor %}
</form>
'''

FILES["templates/accounts/_field.html"] = r'''
{% load i18n %}
<div class="mb-3">
  <label class="pf-label" for="{{ field.id_for_label }}">{{ field.label }}{% if optional %} <span class="pf-optional">({% trans "optional" %})</span>{% endif %}</label>
  {{ field }}
  {% if field.help_text %}<div class="pf-help">{{ field.help_text }}</div>{% endif %}
  {% for error in field.errors %}<div class="pf-error" role="alert">{{ error }}</div>{% endfor %}
</div>
'''

FILES["templates/accounts/_password_field.html"] = r'''
{% load i18n %}
<div class="mb-3">
  <label class="pf-label" for="{{ field.id_for_label }}">{{ field.label }}</label>
  <div class="pf-pw">
    {{ field }}
    <button type="button" class="pf-pw-toggle" data-pw-toggle aria-pressed="false"
            aria-label="{% trans 'Show password' %}"
            data-show-label="{% trans 'Show password' %}" data-hide-label="{% trans 'Hide password' %}">
      <svg class="pf-eye" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
      <svg class="pf-eye-off pf-hide" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>
    </button>
  </div>
  {% if field.help_text %}<div class="pf-help">{{ field.help_text }}</div>{% endif %}
  {% for error in field.errors %}<div class="pf-error" role="alert">{{ error }}</div>{% endfor %}
</div>
'''

FILES["templates/accounts/_form_errors.html"] = r'''
{% if form.non_field_errors %}
<div class="pf-alert pf-alert-error" role="alert">
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
  <div>{% for error in form.non_field_errors %}<div>{{ error }}</div>{% endfor %}</div>
</div>
{% endif %}
'''

FILES["templates/accounts/login.html"] = r'''
{% extends "base_auth.html" %}{% load i18n %}
{% block title %}{% trans "Sign in" %}{% endblock %}
{% block content %}
<h1 class="pf-title">{% trans "Welcome back" %}</h1>
<p class="pf-sub">{% trans "Sign in to see your payment plan." %}</p>
<form method="post" novalidate data-once>
  {% csrf_token %}
  <input type="hidden" name="next" value="{{ next }}">
  {% include "accounts/_form_errors.html" %}
  {% include "accounts/_field.html" with field=form.identifier %}
  {% include "accounts/_password_field.html" with field=form.password %}
  <div class="text-end mb-3"><a class="pf-link-soft" href="{% url 'accounts:forgot_password' %}">{% trans "Forgot password?" %}</a></div>
  <button type="submit" class="btn pf-btn pf-btn-primary">{% trans "Sign in" %}</button>
</form>
<p class="pf-auth-foot">{% trans "New to PFMS?" %} <a class="pf-link" href="{% url 'accounts:register' %}">{% trans "Create an account" %}</a></p>
{% endblock %}
'''

FILES["templates/accounts/register.html"] = r'''
{% extends "base_auth.html" %}{% load i18n %}
{% block title %}{% trans "Create account" %}{% endblock %}
{% block content %}
<h1 class="pf-title">{% trans "Create your account" %}</h1>
<p class="pf-sub">{% trans "Add an email, a mobile number, or both. You can use either one to sign in." %}</p>
<form method="post" novalidate data-once>
  {% csrf_token %}
  {% include "accounts/_form_errors.html" %}
  {% include "accounts/_field.html" with field=form.full_name %}
  {% include "accounts/_field.html" with field=form.email optional=True %}
  {% include "accounts/_field.html" with field=form.mobile optional=True %}
  {% include "accounts/_password_field.html" with field=form.password1 %}
  {% include "accounts/_password_field.html" with field=form.password2 %}
  <button type="submit" class="btn pf-btn pf-btn-primary">{% trans "Create account" %}</button>
</form>
<p class="pf-auth-foot">{% trans "Already have an account?" %} <a class="pf-link" href="{% url 'accounts:login' %}">{% trans "Sign in" %}</a></p>
{% endblock %}
'''

FILES["templates/accounts/forgot_password.html"] = r'''
{% extends "base_auth.html" %}{% load i18n %}
{% block title %}{% trans "Forgot password" %}{% endblock %}
{% block content %}
<h1 class="pf-title">{% trans "Forgot your password?" %}</h1>
<p class="pf-sub">{% trans "Enter your email or mobile number and we will send you a reset link." %}</p>
<form method="post" novalidate data-once>
  {% csrf_token %}
  {% include "accounts/_form_errors.html" %}
  {% include "accounts/_field.html" with field=form.identifier %}
  <button type="submit" class="btn pf-btn pf-btn-primary">{% trans "Send reset link" %}</button>
</form>
<p class="pf-auth-foot"><a class="pf-link" href="{% url 'accounts:login' %}">{% trans "Back to sign in" %}</a></p>
{% endblock %}
'''

FILES["templates/accounts/forgot_password_sent.html"] = r'''
{% extends "base_auth.html" %}{% load i18n %}
{% block title %}{% trans "Check your messages" %}{% endblock %}
{% block content %}
<h1 class="pf-title">{% trans "Check your messages" %}</h1>
<p class="pf-sub">{% trans "If an account matches what you entered, a reset link has been sent. The link works for 24 hours." %}</p>
<div class="pf-alert pf-alert-info" role="note">
  <div>{% trans "Local demo mode: reset emails are saved as files in the sent_emails folder, and reset SMS messages are printed in the terminal running the server." %}</div>
</div>
<a class="btn pf-btn pf-btn-primary" href="{% url 'accounts:login' %}">{% trans "Back to sign in" %}</a>
{% endblock %}
'''

FILES["templates/accounts/password_reset_confirm.html"] = r'''
{% extends "base_auth.html" %}{% load i18n %}
{% block title %}{% trans "Choose a new password" %}{% endblock %}
{% block content %}
{% if validlink %}
<h1 class="pf-title">{% trans "Choose a new password" %}</h1>
<p class="pf-sub">{% trans "Enter your new password twice." %}</p>
<form method="post" novalidate data-once>
  {% csrf_token %}
  {% include "accounts/_form_errors.html" %}
  {% include "accounts/_password_field.html" with field=form.new_password1 %}
  {% include "accounts/_password_field.html" with field=form.new_password2 %}
  <button type="submit" class="btn pf-btn pf-btn-primary">{% trans "Save new password" %}</button>
</form>
{% else %}
<h1 class="pf-title">{% trans "Link not valid" %}</h1>
<div class="pf-alert pf-alert-error" role="alert"><div>{% trans "This reset link is invalid or has expired." %}</div></div>
<a class="btn pf-btn pf-btn-primary" href="{% url 'accounts:forgot_password' %}">{% trans "Request a new link" %}</a>
{% endif %}
{% endblock %}
'''

FILES["templates/accounts/password_reset_complete.html"] = r'''
{% extends "base_auth.html" %}{% load i18n %}
{% block title %}{% trans "Password changed" %}{% endblock %}
{% block content %}
<h1 class="pf-title">{% trans "Password changed" %}</h1>
<div class="pf-alert pf-alert-success" role="status"><div>{% trans "Your password has been updated. You can sign in now." %}</div></div>
<a class="btn pf-btn pf-btn-primary" href="{% url 'accounts:login' %}">{% trans "Sign in" %}</a>
{% endblock %}
'''

FILES["templates/reports/dashboard_stub.html"] = r'''
{% extends "base_auth.html" %}{% load i18n %}
{% block title %}{% trans "Home" %}{% endblock %}
{% block content %}
<h1 class="pf-title">{% blocktrans with name=user.first_name|default:user.username %}Hello, {{ name }}{% endblocktrans %}</h1>
<div class="pf-alert pf-alert-info" role="status">
  <div>{% trans "Temporary page: you are signed in. The real dashboard is built in a later step." %}</div>
</div>
<form method="post" action="{% url 'accounts:logout' %}">
  {% csrf_token %}
  <button type="submit" class="btn pf-btn pf-btn-primary">{% trans "Sign out" %}</button>
</form>
{% endblock %}
'''

# ---------------------------------------------------------------- static
FILES["static/css/app.css"] = r'''
html { -webkit-text-size-adjust: 100%; }
body { font-family: var(--pf-font); background: var(--pf-bg); color: var(--pf-charcoal); font-size: 1rem; line-height: 1.55; }
.pf-hide { display: none !important; }

.pf-auth-wrap { min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 24px 16px; gap: 20px; }
.pf-auth-card { width: 100%; max-width: 440px; background: var(--pf-card); border: 1px solid var(--pf-border); border-radius: 20px; box-shadow: var(--pf-shadow); padding: 32px 28px; }
@media (max-width: 480px) { .pf-auth-card { padding: 24px 18px; border-radius: 18px; } }

.pf-brand { display: flex; align-items: center; gap: 12px; margin-bottom: 24px; }
.pf-brand-mark { width: 44px; height: 44px; border-radius: 12px; background: var(--pf-charcoal); color: #fff; display: grid; place-items: center; flex: none; }
.pf-brand-name { font-weight: 800; font-size: 1.25rem; letter-spacing: .02em; line-height: 1.1; }
.pf-brand-tag { color: var(--pf-muted); font-size: .85rem; }

.pf-title { font-size: 1.5rem; font-weight: 800; margin: 0 0 4px; }
.pf-sub { color: var(--pf-muted); margin-bottom: 20px; }
.pf-label { font-weight: 600; font-size: .95rem; margin-bottom: 6px; display: block; }
.pf-optional { color: var(--pf-muted); font-weight: 500; }

.pf-input.form-control { min-height: 52px; border-radius: 12px; border: 1.5px solid var(--pf-border); padding: 0 14px; font-size: 1rem; color: var(--pf-charcoal); background: #fff; }
.pf-input.form-control:focus { border-color: var(--pf-charcoal); box-shadow: 0 0 0 4px rgba(32, 38, 36, .12); }
.pf-input.form-control.is-invalid { border-color: var(--pf-red); background-image: none; }
.pf-pw { position: relative; }
.pf-pw .pf-input.form-control { padding-right: 56px; }
.pf-pw-toggle { position: absolute; right: 4px; top: 4px; width: 44px; height: 44px; border: 0; background: transparent; color: var(--pf-muted); border-radius: 10px; display: grid; place-items: center; }
.pf-pw-toggle:hover { background: var(--pf-bg); color: var(--pf-charcoal); }
.pf-pw-toggle:focus-visible, .pf-lang button:focus-visible, .pf-btn:focus-visible, .pf-link:focus-visible, .pf-link-soft:focus-visible { outline: 3px solid rgba(32, 38, 36, .35); outline-offset: 2px; }

.pf-btn { min-height: 52px; width: 100%; border-radius: 12px; font-weight: 700; font-size: 1rem; display: flex; align-items: center; justify-content: center; text-decoration: none; }
.pf-btn-primary { background: var(--pf-charcoal); border: 1px solid var(--pf-charcoal); color: #fff; }
.pf-btn-primary:hover, .pf-btn-primary:focus, .pf-btn-primary:active { background: #111715; border-color: #111715; color: #fff; }
.pf-btn:disabled { opacity: .7; }

.pf-error { color: var(--pf-red); font-size: .9rem; margin-top: 6px; }
.pf-help { color: var(--pf-muted); font-size: .85rem; margin-top: 6px; }
.pf-alert { border-radius: 12px; padding: 12px 14px; margin-bottom: 16px; font-size: .95rem; display: flex; gap: 10px; align-items: flex-start; }
.pf-alert svg { flex: none; margin-top: 2px; }
.pf-alert-error { background: var(--pf-red-pale); color: #991B1B; border: 1px solid #FECACA; }
.pf-alert-success { background: var(--pf-green-pale); color: #166534; border: 1px solid #BBF7D0; }
.pf-alert-info { background: var(--pf-amber-pale); color: #92400E; border: 1px solid #FDE2A8; }

.pf-link { color: var(--pf-charcoal); font-weight: 700; text-decoration: underline; text-underline-offset: 3px; }
.pf-link-soft { color: var(--pf-muted); font-weight: 600; font-size: .95rem; text-decoration: none; }
.pf-link-soft:hover { color: var(--pf-charcoal); text-decoration: underline; }
.pf-auth-foot { text-align: center; margin: 22px 0 0; color: var(--pf-muted); }

.pf-lang { display: inline-flex; background: #fff; border: 1px solid var(--pf-border); border-radius: 999px; padding: 4px; gap: 2px; }
.pf-lang button { border: 0; background: transparent; min-height: 44px; padding: 0 16px; border-radius: 999px; font-weight: 600; color: var(--pf-muted); font-family: inherit; }
.pf-lang button[aria-current="true"] { background: var(--pf-charcoal); color: #fff; }
'''

FILES["static/js/auth.js"] = r'''
(function () {
  document.querySelectorAll("[data-pw-toggle]").forEach(function (button) {
    var wrap = button.closest(".pf-pw");
    var input = wrap.querySelector("input");
    var eye = button.querySelector(".pf-eye");
    var eyeOff = button.querySelector(".pf-eye-off");
    button.addEventListener("click", function () {
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      eye.classList.toggle("pf-hide", show);
      eyeOff.classList.toggle("pf-hide", !show);
      button.setAttribute("aria-pressed", show ? "true" : "false");
      button.setAttribute("aria-label", show ? button.dataset.hideLabel : button.dataset.showLabel);
    });
  });

  // Stop double submissions (the server also protects against duplicates).
  document.querySelectorAll("form[data-once]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.dataset.submitted === "1") { event.preventDefault(); return; }
      form.dataset.submitted = "1";
      var submit = form.querySelector("button[type=submit]");
      if (submit) { submit.disabled = true; }
    });
  });
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) { return; }
    document.querySelectorAll("form[data-once]").forEach(function (form) {
      form.dataset.submitted = "";
      var submit = form.querySelector("button[type=submit]");
      if (submit) { submit.disabled = false; }
    });
  });
})();
'''

# ----------------------------------------------------------------- tests
FILES["accounts/tests.py"] = r'''
import contextlib
import io
import re
import tempfile
import uuid
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from .identifiers import normalize_email, normalize_mobile, parse_identifier
from .models import Profile

User = get_user_model()
GOOD_PW = "Sunrise#Lake47"
NEW_PW = "Harvest#Moon92"


def make_user(name="Asha Rao", email=None, mobile=None, password=GOOD_PW, **profile_kwargs):
    user = User.objects.create_user(
        username=uuid.uuid4().hex, password=password, first_name=name, email=email or "",
    )
    Profile.objects.create(user=user, email_normalized=email, mobile=mobile, **profile_kwargs)
    return user


class IdentifierTests(TestCase):
    def test_email_is_trimmed_and_lowercased(self):
        self.assertEqual(normalize_email("  Asha.Rao@Example.COM "), "asha.rao@example.com")

    def test_blank_values_become_none(self):
        self.assertIsNone(normalize_email("   "))
        self.assertIsNone(normalize_mobile(""))

    def test_invalid_email_rejected(self):
        with self.assertRaises(ValidationError):
            normalize_email("not-an-email")

    def test_valid_mobile_formats_normalize_the_same(self):
        for raw in ["9876543210", "98765 43210", "+91 98765-43210", "919876543210",
                    "09876543210", "+919876543210", "(98765) 43210"]:
            self.assertEqual(normalize_mobile(raw), "+919876543210", raw)

    def test_invalid_mobiles_rejected(self):
        for raw in ["12345", "5876543210", "+14155552671", "98765432101", "abcdefghij", "९८७६५४३२१०"]:
            with self.assertRaises(ValidationError, msg=raw):
                normalize_mobile(raw)

    def test_parse_identifier(self):
        self.assertEqual(parse_identifier("A@B.com"), ("email", "a@b.com"))
        self.assertEqual(parse_identifier("98765 43210"), ("mobile", "+919876543210"))
        with self.assertRaises(ValidationError):
            parse_identifier("  ")


class ProfileModelTests(TestCase):
    def test_values_are_normalized_on_save(self):
        user = make_user(email="Asha@Example.com", mobile="98765 43210")
        profile = Profile.objects.get(user=user)
        self.assertEqual(profile.email_normalized, "asha@example.com")
        self.assertEqual(profile.mobile, "+919876543210")

    def test_blank_values_are_stored_as_null(self):
        user = make_user(email="a@example.com", mobile="")
        self.assertIsNone(Profile.objects.get(user=user).mobile)

    def test_profile_needs_email_or_mobile(self):
        user = User.objects.create_user(username=uuid.uuid4().hex, password=GOOD_PW)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Profile.objects.create(user=user)

    def test_duplicate_email_rejected_even_with_different_case(self):
        make_user(email="a@example.com")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_user(email="A@EXAMPLE.com")

    def test_duplicate_mobile_rejected_even_with_different_format(self):
        make_user(mobile="9876543210")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_user(mobile="+91 98765 43210")

    def test_many_profiles_may_have_no_mobile(self):
        make_user(email="a@example.com")
        make_user(email="b@example.com")
        self.assertEqual(Profile.objects.filter(mobile__isnull=True).count(), 2)


class RegistrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse("accounts:register")

    def payload(self, **overrides):
        data = {"full_name": "Asha Rao", "email": "Asha@Example.com", "mobile": "",
                "password1": GOOD_PW, "password2": GOOD_PW}
        data.update(overrides)
        return data

    def test_page_has_two_password_toggles(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-pw-toggle", count=2)

    def test_register_with_email_only_signs_in(self):
        response = self.client.post(self.url, self.payload())
        self.assertRedirects(response, reverse("reports:dashboard"))
        profile = Profile.objects.get()
        self.assertEqual(profile.email_normalized, "asha@example.com")
        self.assertIsNone(profile.mobile)
        user = profile.user
        self.assertEqual(user.first_name, "Asha Rao")
        self.assertNotEqual(user.password, GOOD_PW)
        self.assertTrue(user.check_password(GOOD_PW))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_register_with_mobile_only(self):
        self.client.post(self.url, self.payload(email="", mobile="98765 43210"))
        profile = Profile.objects.get()
        self.assertEqual(profile.mobile, "+919876543210")
        self.assertIsNone(profile.email_normalized)

    def test_register_with_both(self):
        self.client.post(self.url, self.payload(mobile="9876543210"))
        profile = Profile.objects.get()
        self.assertEqual(profile.email_normalized, "asha@example.com")
        self.assertEqual(profile.mobile, "+919876543210")

    def test_email_or_mobile_is_required(self):
        response = self.client.post(self.url, self.payload(email="", mobile=""))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter an email address or a mobile number")
        self.assertEqual(User.objects.count(), 0)

    def test_password_mismatch_rejected(self):
        response = self.client.post(self.url, self.payload(password2="Different#Pass11"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "The two passwords do not match")
        self.assertEqual(User.objects.count(), 0)

    @override_settings(AUTH_PASSWORD_VALIDATORS=[
        {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
        {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
        {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    ])
    def test_weak_password_rejected(self):
        response = self.client.post(self.url, self.payload(password1="12345678", password2="12345678"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(User.objects.count(), 0)

    def test_duplicate_email_rejected_case_insensitively(self):
        make_user(email="asha@example.com")
        response = self.client.post(self.url, self.payload(email="ASHA@EXAMPLE.COM"))
        self.assertContains(response, "already exists")
        self.assertEqual(User.objects.count(), 1)

    def test_duplicate_mobile_rejected_in_any_format(self):
        make_user(mobile="9876543210")
        response = self.client.post(self.url, self.payload(email="", mobile="+91 98765-43210"))
        self.assertContains(response, "already exists")
        self.assertEqual(User.objects.count(), 1)

    def test_invalid_mobile_rejected(self):
        response = self.client.post(self.url, self.payload(email="", mobile="12345"))
        self.assertContains(response, "valid 10-digit")
        self.assertEqual(User.objects.count(), 0)

    def test_current_language_is_saved_on_profile(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "te"
        self.client.post(self.url, self.payload())
        self.assertEqual(Profile.objects.get().language, "te")


class LoginTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse("accounts:login")
        self.user = make_user(email="asha@example.com", mobile="9876543210")
        self.dashboard = reverse("reports:dashboard")

    def attempt(self, identifier, password=GOOD_PW, **extra):
        return self.client.post(self.url, {"identifier": identifier, "password": password, **extra})

    def test_login_page_matches_design_basics(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Plan. Remind. Confirm.")
        self.assertContains(response, "data-pw-toggle")
        for code in ("en", "te", "hi"):
            self.assertContains(response, f'value="{code}"')

    def test_login_with_email_any_case_and_spacing(self):
        for identifier in ["asha@example.com", "ASHA@Example.com", "  asha@example.com  "]:
            response = self.attempt(identifier)
            self.assertRedirects(response, self.dashboard, msg_prefix=identifier)
            self.client.logout()

    def test_login_with_mobile_in_any_format(self):
        for identifier in ["9876543210", "+91 98765 43210", "09876543210"]:
            response = self.attempt(identifier)
            self.assertRedirects(response, self.dashboard, msg_prefix=identifier)
            self.client.logout()

    def test_wrong_password_and_unknown_user_share_one_message(self):
        wrong = self.attempt("asha@example.com", "Wrong#Pass123")
        unknown = self.attempt("nobody@example.com")
        for response in (wrong, unknown):
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "is incorrect")
            self.assertNotIn("_auth_user_id", self.client.session)

    def test_inactive_user_cannot_sign_in(self):
        self.user.is_active = False
        self.user.save()
        response = self.attempt("asha@example.com")
        self.assertContains(response, "is incorrect")

    def test_safe_next_is_followed(self):
        response = self.attempt("asha@example.com", next="/safe-page/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/safe-page/")

    def test_unsafe_next_is_ignored(self):
        response = self.attempt("asha@example.com", next="https://evil.example/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], self.dashboard)

    def test_signed_in_user_is_redirected_from_login(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(self.url), self.dashboard)

    def test_repeated_failures_are_throttled(self):
        for _ in range(5):
            self.attempt("asha@example.com", "Wrong#Pass123")
        response = self.attempt("asha@example.com")
        self.assertContains(response, "Too many failed attempts")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_success_resets_failure_counter(self):
        for _ in range(4):
            self.attempt("asha@example.com", "Wrong#Pass123")
        self.assertEqual(self.attempt("asha@example.com").status_code, 302)
        self.client.logout()
        for _ in range(4):
            self.attempt("asha@example.com", "Wrong#Pass123")
        self.assertEqual(self.attempt("asha@example.com").status_code, 302)

    def test_saved_language_is_applied_when_no_choice_made(self):
        self.user.profile.language = "te"
        self.user.profile.save()
        response = self.attempt("asha@example.com")
        self.assertEqual(response.cookies[settings.LANGUAGE_COOKIE_NAME].value, "te")

    def test_admin_login_by_username_still_works(self):
        User.objects.create_superuser("boss", "boss@example.com", GOOD_PW)
        self.assertTrue(self.client.login(username="boss", password=GOOD_PW))


class LogoutAndAccessTests(TestCase):
    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("reports:dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(reverse("accounts:login")))

    def test_logout_requires_post(self):
        self.client.force_login(make_user(email="asha@example.com"))
        self.assertEqual(self.client.get(reverse("accounts:logout")).status_code, 405)
        response = self.client.post(reverse("accounts:logout"))
        self.assertRedirects(response, reverse("accounts:login"))
        self.assertNotIn("_auth_user_id", self.client.session)


class PasswordResetTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user(email="asha@example.com", mobile="9876543210")
        self.url = reverse("accounts:forgot_password")
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.sms_file = Path(tmp) / "sms.txt"
        self.enterContext(self.settings(SMS_LOG_FILE=self.sms_file))

    def test_email_reset_full_flow(self):
        response = self.client.post(self.url, {"identifier": "ASHA@example.com"})
        self.assertRedirects(response, reverse("accounts:forgot_password_sent"))
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["asha@example.com"])
        match = re.search(r"http://testserver(/accounts/reset/\S+)", message.body)
        self.assertIsNotNone(match)
        link = match.group(1)

        page = self.client.get(link, follow=True)
        self.assertTrue(page.context["validlink"])
        set_url = page.redirect_chain[-1][0]
        done = self.client.post(set_url, {"new_password1": NEW_PW, "new_password2": NEW_PW})
        self.assertRedirects(done, reverse("accounts:password_reset_complete"))

        self.assertTrue(self.client.login(username="asha@example.com", password=NEW_PW))
        self.client.logout()
        self.assertFalse(self.client.login(username="asha@example.com", password=GOOD_PW))
        self.assertFalse(self.client.get(link).context["validlink"])

    def test_unknown_email_gets_same_response_and_no_mail(self):
        response = self.client.post(self.url, {"identifier": "nobody@example.com"})
        self.assertRedirects(response, reverse("accounts:forgot_password_sent"))
        self.assertEqual(len(mail.outbox), 0)

    def test_invalid_identifier_gets_same_response(self):
        response = self.client.post(self.url, {"identifier": "abc"})
        self.assertRedirects(response, reverse("accounts:forgot_password_sent"))
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(self.sms_file.exists())

    def test_mobile_reset_writes_simulated_sms(self):
        with contextlib.redirect_stdout(io.StringIO()):
            response = self.client.post(self.url, {"identifier": "98765 43210"})
        self.assertRedirects(response, reverse("accounts:forgot_password_sent"))
        self.assertEqual(len(mail.outbox), 0)
        text = self.sms_file.read_text(encoding="utf-8")
        self.assertIn("+919876543210", text)
        self.assertIn("/accounts/reset/", text)

    def test_inactive_user_gets_nothing(self):
        self.user.is_active = False
        self.user.save()
        self.client.post(self.url, {"identifier": "asha@example.com"})
        self.assertEqual(len(mail.outbox), 0)


class LanguageTests(TestCase):
    def test_language_switch_sets_cookie(self):
        response = self.client.post(
            reverse("set_language"), {"language": "hi", "next": reverse("accounts:login")},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.cookies[settings.LANGUAGE_COOKIE_NAME].value, "hi")
'''

# ------------------------------------------------------------ write files
def write(rel, content):
    path = ROOT / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    content = content.lstrip("\n")
    if path.exists():
        if path.read_text() == content:
            return
        shutil.copy2(path, backup / rel.replace("/", "__"))
    path.write_text(content)
    print(f"[ok] wrote {rel}")

for rel, content in FILES.items():
    write(rel, content)

# ------------------------------------------------- settings + urls blocks
if "# >>> PFMS ACCOUNTS" not in settings_path.read_text():
    block = r'''

# >>> PFMS ACCOUNTS (managed block) >>>
from pathlib import Path as _P2
_B2 = _P2(__file__).resolve().parent.parent

AUTHENTICATION_BACKENDS = [
    "accounts.backends.IdentifierBackend",
    "django.contrib.auth.backends.ModelBackend",  # keeps /admin/ username login working
]
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24
SMS_LOG_FILE = _B2 / "sent_sms" / "sms_log.txt"  # simulated SMS, local demo only
LANGUAGE_COOKIE_AGE = 60 * 60 * 24 * 365
LANGUAGE_COOKIE_SAMESITE = "Lax"
# <<< PFMS ACCOUNTS <<<
'''
    settings_path.write_text(settings_path.read_text().rstrip("\n") + "\n" + block)
    print("[ok] settings block appended")

if "# >>> PFMS ACCOUNTS URLS" not in urls_path.read_text():
    block = r'''

# >>> PFMS ACCOUNTS URLS (managed block) >>>
from django.urls import include as _include, path as _path  # noqa: E402

urlpatterns += [
    _path("i18n/", _include("django.conf.urls.i18n")),
    _path("accounts/", _include("accounts.urls")),
    _path("", _include("reports.urls")),
]
# <<< PFMS ACCOUNTS URLS <<<
'''
    urls_path.write_text(urls_path.read_text().rstrip("\n") + "\n" + block)
    print("[ok] urls block appended")

gi = ROOT / ".gitignore"
lines = gi.read_text().splitlines() if gi.exists() else []
if "sent_sms/" not in lines:
    with gi.open("a") as handle:
        handle.write("sent_sms/\n")
    print("[ok] .gitignore: sent_sms/")

# ------------------------------------------------------------ run checks
def run(args, title):
    print(f"\n--- {title} ---")
    result = subprocess.run([sys.executable, "manage.py", *args], capture_output=True, text=True)
    output = (result.stdout + result.stderr).strip()
    print(output[-6000:])
    if result.returncode != 0:
        print(f"\nRESULT: FAILED at '{title}'. Later steps were not run. Paste this output.")
        sys.exit(1)

run(["check"], "system check")
run(["makemigrations", "accounts"], "create accounts migration")
run(["makemigrations", "--check", "--dry-run"], "confirm no other model changes")
run(["migrate"], "apply migrations")
run(["test", "accounts"], "authentication tests")
print("\nRESULT: PASSED (checks, migration and tests all succeeded)")
