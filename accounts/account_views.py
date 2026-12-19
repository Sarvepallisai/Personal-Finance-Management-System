from django.contrib import messages
from django.contrib.auth import logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from payments import demo

from . import data
from .forms import ConfirmWordForm, ContactForm, PFPasswordChangeForm, ReauthForm
from .models import Profile


def _page(request, **forms):
    profile = get_object_or_404(Profile, user=request.user)
    context = {
        "profile": profile,
        "has_sample": demo.has_sample(request.user),
        "contact_form": ContactForm(request.user, request, initial={
            "email": profile.email_normalized, "mobile": profile.mobile}),
        "password_form": PFPasswordChangeForm(request.user),
        "clear_form": ConfirmWordForm(request.user, request),
        "delete_form": ConfirmWordForm(request.user, request),
    }
    context.update(forms)
    return render(request, "accounts/manage.html", context)


@login_required
def manage(request):
    return _page(request)


@login_required
@require_GET
def export_json(request):
    stamp = timezone.localdate().isoformat()
    response = HttpResponse(data.export_json_bytes(request.user), content_type="application/json; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="pfms-my-data-{stamp}.json"'
    return response


@sensitive_post_parameters()
@login_required
@require_POST
def contact(request):
    form = ContactForm(request.user, request, request.POST)
    if form.is_valid():
        try:
            form.save()
        except IntegrityError:
            form.add_error(None, _("An account with these details already exists."))
        else:
            messages.success(request, _("Contact details updated."))
            return redirect("accounts:manage")
    return _page(request, contact_form=form)


@sensitive_post_parameters()
@login_required
@require_POST
def password(request):
    form = PFPasswordChangeForm(request.user, request.POST)
    if form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, _("Your password has been changed."))
        return redirect("accounts:manage")
    return _page(request, password_form=form)


@login_required
@require_POST
def sample_add(request):
    added = demo.load_sample_data(request.user)
    messages.success(request, _("Sample payments added.") if added else _("Sample data is already present."))
    return redirect("accounts:manage")


@sensitive_post_parameters()
@login_required
@require_POST
def sample_remove(request):
    data.purge_payment_data(request.user, only_sample=True)
    messages.success(request, _("Sample payments removed."))
    return redirect("accounts:manage")


@sensitive_post_parameters()
@login_required
@require_POST
def clear_data(request):
    form = ConfirmWordForm(request.user, request, request.POST)
    if form.is_valid():
        data.purge_payment_data(request.user)
        messages.success(request, _("All your payments and history were deleted. Your account is unchanged."))
        return redirect("accounts:manage")
    return _page(request, clear_form=form)


@sensitive_post_parameters()
@login_required
@require_POST
def delete_account(request):
    form = ConfirmWordForm(request.user, request, request.POST)
    if form.is_valid():
        user = request.user
        logout(request)
        data.delete_account(user)
        return redirect("accounts:login")
    return _page(request, delete_form=form)
