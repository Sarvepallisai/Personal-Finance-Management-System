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
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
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


@never_cache
@ensure_csrf_cookie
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


@never_cache
@ensure_csrf_cookie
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


@never_cache
@ensure_csrf_cookie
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
