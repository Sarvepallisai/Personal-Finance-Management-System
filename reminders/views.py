from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import BooleanField, Case, Q, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import Profile
from payments import services as payment_services
from payments.forms import SnoozeForm
from payments.models import Commitment, PaymentOccurrence

from . import services
from .context import actionable_occurrences
from .forms import ProfileForm, RulesForm, initial_from, save_rules
from .models import Notification, ReminderRun, ReminderSetting


# ------------------------------------------------------- notifications
@login_required
def notification_list(request):
    channel = request.GET.get("channel")
    if channel not in ("IN_APP", "EMAIL", "SMS_SIM"):
        channel = "IN_APP"
    queryset = Notification.objects.filter(user=request.user, channel=channel).select_related("occurrence").annotate(
        actionable=Case(When(occurrence_id__in=actionable_occurrences(request.user), then=Value(True)),
                        default=Value(False), output_field=BooleanField()))
    page = Paginator(queryset, 30).get_page(request.GET.get("page"))
    return render(request, "reminders/notification_list.html", {"page": page, "channel": channel})


@login_required
@require_POST
def notification_open(request, pk):
    note = get_object_or_404(Notification, pk=pk, user=request.user)
    if note.read_at is None:
        note.read_at = timezone.now()
        note.save(update_fields=["read_at"])
    return redirect("payments:occurrence_detail", pk=note.occurrence_id)


@login_required
@require_POST
def notifications_read_all(request):
    Notification.objects.filter(user=request.user, channel="IN_APP", read_at__isnull=True).update(read_at=timezone.now())
    return redirect("reminders:notifications")


@login_required
@require_POST
def snooze(request, pk):
    occ = get_object_or_404(PaymentOccurrence, pk=pk, user=request.user)  # 404 for other people's payments
    form = SnoozeForm(request.POST)
    if form.is_valid():
        until = payment_services.snooze_until_for(form.cleaned_data["when"])
        try:
            payment_services.snooze_occurrence(request.user, occ.pk, until)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, _("Reminders paused. The due date has not changed."))
    else:
        messages.error(request, _("Choose when to be reminded."))
    target = request.POST.get("next") or ""
    if not (target and url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure())):
        target = reverse("reports:dashboard")
    return redirect(target)


# ------------------------------------------------------------- settings
def _profile_or_404(request):
    return get_object_or_404(Profile, user=request.user)


def _contact_flags(profile, user):
    return bool(profile.email_normalized or user.email), bool(profile.mobile)


def _render_settings(request, profile_form=None, rules_form=None):
    profile = _profile_or_404(request)
    email_ok, mobile_ok = _contact_flags(profile, request.user)
    default = ReminderSetting.objects.filter(user=request.user, commitment__isnull=True).first()
    custom = set(
        ReminderSetting.objects.filter(user=request.user, commitment__isnull=False).values_list("commitment_id", flat=True)
    )
    last_run = ReminderRun.objects.filter(Q(user=request.user) | Q(user__isnull=True)).first()
    return render(request, "reminders/settings.html", {
        "profile_form": profile_form or ProfileForm(initial={"full_name": request.user.first_name, "language": profile.language}),
        "rules_form": rules_form or RulesForm(initial=initial_from(default), email_ok=email_ok, mobile_ok=mobile_ok),
        "commitments": Commitment.objects.filter(user=request.user, is_active=True).order_by("title", "id"),
        "custom": custom,
        "last_run": last_run,
    })


@login_required
def settings_page(request):
    return _render_settings(request)


@login_required
@require_POST
def settings_profile(request):
    profile = _profile_or_404(request)
    form = ProfileForm(request.POST)
    if not form.is_valid():
        return _render_settings(request, profile_form=form)
    request.user.first_name = form.cleaned_data["full_name"][:150]
    request.user.save(update_fields=["first_name"])
    profile.language = form.cleaned_data["language"]
    profile.save(update_fields=["language", "updated_at"])
    messages.success(request, _("Settings saved."))
    response = redirect("reminders:settings")
    response.set_cookie(
        settings.LANGUAGE_COOKIE_NAME, profile.language, max_age=settings.LANGUAGE_COOKIE_AGE,
        path=settings.LANGUAGE_COOKIE_PATH, samesite=settings.LANGUAGE_COOKIE_SAMESITE,
    )
    return response


@login_required
@require_POST
def settings_reminders(request):
    profile = _profile_or_404(request)
    email_ok, mobile_ok = _contact_flags(profile, request.user)
    form = RulesForm(request.POST, email_ok=email_ok, mobile_ok=mobile_ok)
    if not form.is_valid():
        return _render_settings(request, rules_form=form)
    save_rules(request.user, None, form.cleaned_data)
    messages.success(request, _("Reminder rules saved."))
    return redirect("reminders:settings")


@login_required
@require_POST
def process_now(request):
    created = services.process_user(request.user, source="MANUAL")
    messages.success(request, _("Created %(n)s new reminders.") % {"n": created})
    return redirect("reminders:settings")


@login_required
@require_http_methods(["GET", "POST"])
def commitment_reminders(request, pk):
    commitment = get_object_or_404(Commitment, pk=pk, user=request.user)
    profile = _profile_or_404(request)
    email_ok, mobile_ok = _contact_flags(profile, request.user)
    own = ReminderSetting.objects.filter(user=request.user, commitment=commitment).first()
    base = own or ReminderSetting.objects.filter(user=request.user, commitment__isnull=True).first()
    form = RulesForm(request.POST or None, initial=initial_from(base), email_ok=email_ok, mobile_ok=mobile_ok)
    if request.method == "POST" and form.is_valid():
        save_rules(request.user, commitment, form.cleaned_data)
        messages.success(request, _("Reminder rules saved."))
        return redirect("reminders:settings")
    return render(request, "reminders/commitment_settings.html", {"form": form, "c": commitment, "has_custom": own is not None})


@login_required
@require_POST
def commitment_reminders_reset(request, pk):
    commitment = get_object_or_404(Commitment, pk=pk, user=request.user)
    ReminderSetting.objects.filter(user=request.user, commitment=commitment).delete()
    messages.success(request, _("This payment now uses your default reminder rules."))
    return redirect("reminders:settings")
