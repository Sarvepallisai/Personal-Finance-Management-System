"""PFMS Step 4: Dashboard, reminders, reports, settings. Safe to re-run."""
import shutil, subprocess, sys, time
from pathlib import Path

ROOT = Path.cwd()
for needed in ["manage.py", "payments/services.py", "reports", "reminders", "templates/base_app.html"]:
    if not (ROOT / needed).exists():
        sys.exit(f"Missing '{needed}'. Run from ~/Documents/PFMS after Step 3.")
settings_path, urls_path = ROOT / "config/settings.py", ROOT / "config/urls.py"
backup = ROOT / ".backups" / (time.strftime("%Y%m%d_%H%M%S") + "_step04")
backup.mkdir(parents=True)
for name in ["config/settings.py", "config/urls.py", "db.sqlite3"]:
    if (ROOT / name).exists():
        shutil.copy2(ROOT / name, backup / name.replace("/", "__"))
print(f"[ok] Backup in {backup.relative_to(ROOT)}")

FILES = {}

# ============================================================ reminders
FILES["reminders/management/__init__.py"] = ""
FILES["reminders/management/commands/__init__.py"] = ""

FILES["reminders/models.py"] = r'''
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _


def default_days_before():
    return [7, 3, 1]


class ReminderSetting(models.Model):
    # commitment NULL = the user's default rules.
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reminder_settings")
    commitment = models.ForeignKey(
        "payments.Commitment", null=True, blank=True, on_delete=models.CASCADE, related_name="reminder_settings",
    )
    days_before = models.JSONField(default=default_days_before)
    remind_on_due_day = models.BooleanField(default=True)
    overdue_first_day = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(30)])
    overdue_repeat_days = models.PositiveSmallIntegerField(default=3, validators=[MinValueValidator(1), MaxValueValidator(30)])
    in_app = models.BooleanField(default=True)
    email = models.BooleanField(default=False)
    sms = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "commitment"], condition=Q(commitment__isnull=False),
                name="reminder_setting_unique_commitment",
            ),
            models.UniqueConstraint(
                fields=["user"], condition=Q(commitment__isnull=True), name="reminder_setting_unique_default",
            ),
            models.CheckConstraint(condition=Q(overdue_first_day__gte=1), name="reminder_first_day_min"),
            models.CheckConstraint(condition=Q(overdue_repeat_days__gte=1), name="reminder_repeat_min"),
        ]

    def save(self, *args, **kwargs):
        if self.commitment_id and self.commitment.user_id != self.user_id:
            raise ValidationError(_("A reminder rule must belong to the same user as its payment."))
        super().save(*args, **kwargs)


class Notification(models.Model):
    class Channel(models.TextChoices):
        IN_APP = "IN_APP", _("In the app")
        EMAIL = "EMAIL", _("Email")
        SMS_SIM = "SMS_SIM", _("Simulated SMS")

    class Delivery(models.TextChoices):
        PENDING = "PENDING", _("Pending")
        SENT = "SENT", _("Sent")
        FAILED = "FAILED", _("Failed")

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    occurrence = models.ForeignKey("payments.PaymentOccurrence", on_delete=models.PROTECT, related_name="notifications")
    channel = models.CharField(max_length=8, choices=Channel.choices)
    offset_days = models.SmallIntegerField()  # the reminder slot, e.g. -7 or +4
    title = models.CharField(max_length=120)
    message = models.TextField()
    delivery_status = models.CharField(max_length=8, choices=Delivery.choices, default=Delivery.PENDING)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "channel", "read_at"], name="notif_user_chan_read_idx")]
        constraints = [
            models.UniqueConstraint(fields=["occurrence", "channel", "offset_days"], name="notification_unique_slot"),
        ]

    def save(self, *args, **kwargs):
        if self.occurrence.user_id != self.user_id:
            raise ValidationError(_("A notification must belong to the same user as its payment."))
        super().save(*args, **kwargs)

    def __str__(self):
        return self.title


class ReminderRun(models.Model):
    class Source(models.TextChoices):
        COMMAND = "COMMAND", "Command"
        LOGIN = "LOGIN", "Automatic"
        MANUAL = "MANUAL", "Manual"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    ran_at = models.DateTimeField(auto_now_add=True)
    created_count = models.PositiveIntegerField(default=0)
    source = models.CharField(max_length=8, choices=Source.choices)

    class Meta:
        ordering = ["-ran_at", "-id"]
'''

FILES["reminders/admin.py"] = r'''
from django.contrib import admin

from .models import Notification, ReminderRun, ReminderSetting

admin.site.register(ReminderSetting)
admin.site.register(ReminderRun)


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "channel", "offset_days", "delivery_status", "created_at")
    list_filter = ("channel", "delivery_status")
'''

FILES["reminders/services.py"] = r'''
import logging
from dataclasses import dataclass
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone, translation
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from accounts.models import Profile
from core.formatting import format_inr
from core.sms import send_sms_simulated
from payments import services as payment_services
from payments.models import PaymentOccurrence
from payments.status import settlement

from .models import Notification, ReminderRun, ReminderSetting

logger = logging.getLogger(__name__)
WINDOW_DAYS = 30


@dataclass(frozen=True)
class Rules:
    days_before: tuple = (7, 3, 1)
    remind_on_due_day: bool = True
    overdue_first_day: int = 1
    overdue_repeat_days: int = 3
    in_app: bool = True
    email: bool = False
    sms: bool = False


def rules_from(setting):
    if setting is None:
        return Rules()
    days = tuple(sorted(
        {d for d in (setting.days_before or []) if isinstance(d, int) and not isinstance(d, bool) and 0 < d <= WINDOW_DAYS},
        reverse=True,
    ))
    return Rules(days, setting.remind_on_due_day, max(setting.overdue_first_day, 1),
                 max(setting.overdue_repeat_days, 1), setting.in_app, setting.email, setting.sms)


def load_rules(user):
    default, per_commitment = Rules(), {}
    for setting in ReminderSetting.objects.filter(user=user):
        if setting.commitment_id is None:
            default = rules_from(setting)
        else:
            per_commitment[setting.commitment_id] = rules_from(setting)
    return default, per_commitment


def latest_slot(offset, rules):
    # offset = today - due_date (negative = before the due date).
    # Returns the latest reminder slot that has already arrived, or None.
    # Only the latest slot is used, so a missed run never floods the user.
    slots = [-d for d in rules.days_before if -d <= offset]
    if rules.remind_on_due_day and offset >= 0:
        slots.append(0)
    first, step = rules.overdue_first_day, rules.overdue_repeat_days
    if offset >= first:
        slots.append(first + ((offset - first) // step) * step)
    return max(slots) if slots else None


def _contacts(user):
    profile = Profile.objects.filter(user=user).first()
    email = (profile.email_normalized if profile else None) or user.email or None
    return email, (profile.mobile if profile else None), (profile.language if profile else "en")


def build_message(occ, offset, language):
    with translation.override(language):
        params = {"title": occ.title_snapshot, "days": abs(offset)}
        if offset < -1:
            title = _("%(title)s is due in %(days)s days") % params
        elif offset == -1:
            title = _("%(title)s is due tomorrow") % params
        elif offset == 0:
            title = _("%(title)s is due today") % params
        elif offset == 1:
            title = _("%(title)s was due yesterday") % params
        else:
            title = _("%(title)s was due %(days)s days ago") % params
        if occ.expected_amount is None:
            amount = _("to be confirmed")
        else:
            amount = format_inr(occ.expected_amount - occ.paid_total)
        message = _("Due on %(date)s. Amount: %(amount)s. Please confirm in PFMS after you pay.") % {
            "date": date_format(occ.due_date, "j M Y"), "amount": amount,
        }
    return title[:120], message


def _deliver(user, occ, channel, slot, title, message, email, mobile):
    try:
        with transaction.atomic():
            note, created = Notification.objects.get_or_create(
                occurrence=occ, channel=channel, offset_days=slot,
                defaults={
                    "user": user, "title": title, "message": message,
                    "delivery_status": "SENT" if channel == "IN_APP" else "PENDING",
                },
            )
    except IntegrityError:
        return False
    if not created:
        return False
    if channel != "IN_APP":
        try:
            if channel == "EMAIL":
                send_mail(title, message, None, [email])
            else:
                send_sms_simulated(mobile, f"PFMS: {title}. {message}")
            note.delivery_status = "SENT"
        except Exception:
            logger.exception("Reminder delivery failed")
            note.delivery_status = "FAILED"
        note.save(update_fields=["delivery_status"])
    return True


def process_user(user, today=None, now=None, source="LOGIN"):
    # Idempotent: the unique (occurrence, channel, slot) rule prevents duplicates.
    now = now or timezone.now()
    today = today or timezone.localdate(now)
    payment_services.ensure_occurrences(user, today=today)
    default_rules, per_commitment = load_rules(user)
    email, mobile, language = _contacts(user)
    rows = (
        PaymentOccurrence.objects.for_user(user)
        .filter(is_cancelled=False, due_date__lte=today + timedelta(days=WINDOW_DAYS))
        .with_paid().select_related("commitment")
    )
    created = 0
    for occ in rows:
        if settlement(occ.expected_amount, occ.paid_total) in ("PAID", "NONE"):
            continue
        if occ.snoozed_until and now < occ.snoozed_until:
            continue
        rules = per_commitment.get(occ.commitment_id, default_rules)
        offset = (today - occ.due_date).days
        slot = latest_slot(offset, rules)
        if slot is None:
            continue
        title, message = build_message(occ, offset, language)
        for channel, wanted, possible in (
            ("IN_APP", rules.in_app, True), ("EMAIL", rules.email, bool(email)), ("SMS_SIM", rules.sms, bool(mobile)),
        ):
            if wanted and possible and _deliver(user, occ, channel, slot, title, message, email, mobile):
                created += 1
    if source != "LOGIN" or created:
        ReminderRun.objects.create(user=user, created_count=created, source=source)
    return created


def process_all(source="COMMAND"):
    total = 0
    for user in get_user_model().objects.filter(is_active=True).iterator():
        try:
            total += process_user(user, source="LOGIN")
        except Exception:
            logger.exception("Reminder processing failed for user %s", user.pk)
    ReminderRun.objects.create(user=None, created_count=total, source=source)
    return total
'''

FILES["reminders/management/commands/process_reminders.py"] = r'''
import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from reminders import services


class Command(BaseCommand):
    help = "Create due reminders for all users. Use --loop SECONDS to keep running as a simple local scheduler."

    def add_arguments(self, parser):
        parser.add_argument("--loop", type=int, default=0, help="Repeat every N seconds (minimum 30). 0 = run once.")

    def handle(self, *args, **options):
        interval = options["loop"]
        while True:
            total = services.process_all(source="COMMAND")
            stamp = timezone.localtime().strftime("%Y-%m-%d %H:%M:%S")
            self.stdout.write(f"{stamp}  new reminders: {total}")
            if interval <= 0:
                break
            try:
                time.sleep(max(interval, 30))
            except KeyboardInterrupt:
                self.stdout.write("Stopped.")
                break
'''

FILES["reminders/middleware.py"] = r'''
import logging
import time

from . import services

logger = logging.getLogger(__name__)
INTERVAL_SECONDS = 300
SKIP_PREFIXES = ("/static/", "/admin/", "/i18n/")


class LazyReminderMiddleware:
    # Without a scheduler, reminders are created when a signed-in user opens a page
    # (at most once every 5 minutes per session).
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            user is not None and user.is_authenticated and request.method == "GET"
            and not request.path.startswith(SKIP_PREFIXES)
        ):
            last = request.session.get("pfms_reminders_at", 0)
            if time.time() - last > INTERVAL_SECONDS:
                request.session["pfms_reminders_at"] = time.time()
                try:
                    services.process_user(user, source="LOGIN")
                except Exception:
                    logger.exception("Automatic reminder processing failed")
        return self.get_response(request)
'''

FILES["reminders/context.py"] = r'''
from .models import Notification


def bell(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    queryset = Notification.objects.filter(user=user, channel="IN_APP")
    return {
        "pf_unread": queryset.filter(read_at__isnull=True).count(),
        "pf_recent": list(queryset[:5]),
    }
'''

FILES["reminders/forms.py"] = r'''
from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from accounts.models import Profile
from payments.forms import PFFormMixin

from .models import ReminderSetting


def initial_from(setting):
    if setting is None:
        return {"days_before": "7, 3, 1", "remind_on_due_day": True, "overdue_first_day": 1,
                "overdue_repeat_days": 3, "in_app": True, "email": False, "sms": False}
    return {
        "days_before": ", ".join(str(d) for d in setting.days_before),
        "remind_on_due_day": setting.remind_on_due_day, "overdue_first_day": setting.overdue_first_day,
        "overdue_repeat_days": setting.overdue_repeat_days, "in_app": setting.in_app,
        "email": setting.email, "sms": setting.sms,
    }


class RulesForm(PFFormMixin, forms.Form):
    days_before = forms.CharField(
        label=_("Remind me this many days before"), required=False,
        help_text=_("Numbers separated by commas, for example 7, 3, 1. Leave blank for none."),
    )
    remind_on_due_day = forms.BooleanField(label=_("Remind me on the due date"), required=False)
    overdue_first_day = forms.IntegerField(label=_("First reminder after the due date (days)"), min_value=1, max_value=30)
    overdue_repeat_days = forms.IntegerField(label=_("Then repeat every (days)"), min_value=1, max_value=30)
    in_app = forms.BooleanField(label=_("In the app"), required=False)
    email = forms.BooleanField(label=_("Email (saved as a file in demo mode)"), required=False)
    sms = forms.BooleanField(label=_("SMS (simulated in demo mode)"), required=False)

    def __init__(self, *args, email_ok=True, mobile_ok=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.email_ok, self.mobile_ok = email_ok, mobile_ok
        for name in ("remind_on_due_day", "in_app", "email", "sms"):
            self.fields[name].widget.attrs["class"] = "form-check-input"

    def clean_days_before(self):
        raw = (self.cleaned_data.get("days_before") or "").replace("،", ",")
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        try:
            numbers = [int(p) for p in parts]
        except ValueError:
            raise ValidationError(_("Enter whole numbers separated by commas."))
        if any(n < 1 or n > 30 for n in numbers):
            raise ValidationError(_("Each number must be between 1 and 30."))
        unique = sorted(set(numbers), reverse=True)
        if len(unique) > 6:
            raise ValidationError(_("Use at most 6 reminder days."))
        return unique

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("email") and not self.email_ok:
            self.add_error("email", _("Add an email address to your account first."))
        if cleaned.get("sms") and not self.mobile_ok:
            self.add_error("sms", _("Add a mobile number to your account first."))
        return cleaned


@transaction.atomic
def save_rules(user, commitment, data):
    setting, _created = ReminderSetting.objects.update_or_create(
        user=user, commitment=commitment,
        defaults={
            "days_before": data["days_before"], "remind_on_due_day": data["remind_on_due_day"],
            "overdue_first_day": data["overdue_first_day"], "overdue_repeat_days": data["overdue_repeat_days"],
            "in_app": data["in_app"], "email": data["email"], "sms": data["sms"],
        },
    )
    return setting


class ProfileForm(PFFormMixin, forms.Form):
    full_name = forms.CharField(label=_("Full name"), max_length=100)
    language = forms.ChoiceField(label=_("Language"), choices=Profile.LANGUAGE_CHOICES)

    def clean_full_name(self):
        name = " ".join(self.cleaned_data["full_name"].split())
        if len(name) < 2:
            raise ValidationError(_("Please enter your full name."))
        return name
'''

FILES["reminders/views.py"] = r'''
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import Profile
from payments import services as payment_services
from payments.forms import SnoozeForm
from payments.models import Commitment

from . import services
from .forms import ProfileForm, RulesForm, initial_from, save_rules
from .models import Notification, ReminderRun, ReminderSetting


# ------------------------------------------------------- notifications
@login_required
def notification_list(request):
    queryset = Notification.objects.filter(user=request.user, channel="IN_APP")
    page = Paginator(queryset, 30).get_page(request.GET.get("page"))
    return render(request, "reminders/notification_list.html", {"page": page})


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
    form = SnoozeForm(request.POST)
    if form.is_valid():
        until = payment_services.snooze_until_for(form.cleaned_data["when"])
        try:
            payment_services.snooze_occurrence(request.user, pk, until)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, _("Reminders paused. The due date has not changed."))
    else:
        payment_services.snooze_occurrence  # keeps ownership errors explicit below
        get_object_or_404(Commitment.objects.none().model.objects.none() or Commitment, pk=0) if False else None
    target = request.POST.get("next") or ""
    if not (target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()})):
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
'''

FILES["reminders/urls.py"] = r'''
from django.urls import path

from . import views

app_name = "reminders"

urlpatterns = [
    path("notifications/", views.notification_list, name="notifications"),
    path("notifications/read-all/", views.notifications_read_all, name="notifications_read_all"),
    path("notifications/<int:pk>/open/", views.notification_open, name="notification_open"),
    path("snooze/<int:pk>/", views.snooze, name="snooze"),
    path("settings/", views.settings_page, name="settings"),
    path("settings/profile/", views.settings_profile, name="settings_profile"),
    path("settings/reminders/", views.settings_reminders, name="settings_reminders"),
    path("settings/reminders/process/", views.process_now, name="process_now"),
    path("settings/reminders/<int:pk>/", views.commitment_reminders, name="commitment_reminders"),
    path("settings/reminders/<int:pk>/reset/", views.commitment_reminders_reset, name="commitment_reminders_reset"),
]
'''

# =============================================================== reports
FILES["reports/analytics.py"] = r'''
import math
from datetime import date
from decimal import Decimal

from django.utils.formats import date_format
from django.utils.translation import gettext as _

from core.formatting import format_inr
from core.templatetags.pf_extras import CATEGORY_ICONS
from payments import scheduling
from payments import services as payment_services
from payments.models import ZERO, Category, PaymentOccurrence
from payments.status import decorate, needs_confirmation
from payments.timetable import build_timetable

# (segment colour, text colour on that segment): muted greens, ambers and greys.
CATEGORY_STYLE = {
    "LOAN_EMI": ("#3F7D58", "#FFFFFF"),
    "CREDIT_CARD": ("#D9A441", "#202624"),
    "RENT": ("#94A3B8", "#202624"),
    "UTILITY": ("#8FBF9F", "#202624"),
    "OTHER": ("#E3C88A", "#202624"),
}


def greeting(hour):
    if hour < 12:
        return _("Good morning")
    if hour < 17:
        return _("Good afternoon")
    return _("Good evening")


def nice_axis(max_value, ticks=4):
    # Returns (axis_max, step): 4 equal steps with round labels such as 2K, 4K, 6K, 8K.
    value = float(max_value)
    if value <= 0:
        return 4000.0, 1000.0
    raw = value / ticks
    magnitude = 10 ** math.floor(math.log10(raw))
    step = magnitude
    for factor in (1, 2, 2.5, 5, 10):
        step = factor * magnitude
        if step * ticks >= value:
            break
    return step * ticks, step


def allocate_percentages(values):
    # Whole-number percentages that add up to exactly 100 (largest remainder method).
    values = [Decimal(v) for v in values]
    total = sum(values, ZERO)
    if total <= 0:
        return [0] * len(values)
    raw = [v * 100 / total for v in values]
    base = [int(r) for r in raw]
    order = sorted(range(len(values)), key=lambda i: raw[i] - base[i], reverse=True)
    for i in order[: 100 - sum(base)]:
        base[i] += 1
    return base


def dashboard_data(user, year, month, today):
    tt = build_timetable(user, year, month, today)
    days = []
    for group in tt["groups"]:
        paid = needs = upcoming = ZERO
        for occ in group["items"]:
            if occ.expected_amount is None or occ.settlement_code == "NONE":
                occ.buckets = "always"
                continue
            buckets = []
            if occ.paid_amount > 0:
                paid += occ.paid_amount
                buckets.append("paid")
            if occ.remaining and occ.remaining > 0:
                if needs_confirmation(occ):
                    needs += occ.remaining
                    buckets.append("needs")
                else:
                    upcoming += occ.remaining
                    buckets.append("upcoming")
            occ.buckets = " ".join(buckets) or "paid"
        days.append({
            "date": group["date"].isoformat(), "label": date_format(group["date"], "j M"),
            "paid": float(paid), "needs": float(needs), "upcoming": float(upcoming),
            "total": float(paid + needs + upcoming), "unknown": group["unknown_count"],
        })
    axis_max, step = nice_axis(max((d["total"] for d in days), default=0))

    totals = {}
    for group in tt["groups"]:
        for occ in group["items"]:
            if not occ.expected_amount:
                continue
            row = totals.setdefault(occ.category_snapshot, [ZERO, ZERO])
            row[0] += occ.expected_amount
            row[1] += occ.paid_amount
    ordered = sorted(totals.items(), key=lambda item: item[1][0], reverse=True)
    amounts = [row[0] for _key, row in ordered]
    percents = allocate_percentages(amounts)
    total = sum(amounts, ZERO)
    names = dict(Category.choices)
    categories = []
    for (key, (amount, paid)), percent in zip(ordered, percents):
        color, text = CATEGORY_STYLE[key]
        categories.append({
            "key": key, "name": str(names[key]), "icon": CATEGORY_ICONS.get(key, "wallet2"),
            "amount": amount, "paid": paid, "percent": percent,
            "paid_percent": min(int(paid * 100 / amount), 100),
            "share": float(amount / total), "color": color, "text": text,
        })
    chart = {
        "axisMax": axis_max, "step": step, "days": days,
        "labels": {"paid": _("Paid"), "needs": _("Needs confirmation"), "upcoming": _("Upcoming"),
                   "total": _("Total payments")},
        "categories": [
            {"name": c["name"], "amount": float(c["amount"]), "percent": c["percent"], "share": c["share"],
             "color": c["color"], "text": c["text"]} for c in categories
        ],
        "total": float(total), "totalLabel": format_inr(total),
    }
    return {"tt": tt, "chart": chart, "categories": categories, "total": total}


def attention_items(user, today):
    rows = list(
        PaymentOccurrence.objects.for_user(user).filter(is_cancelled=False, due_date__lte=today)
        .with_paid().select_related("commitment").order_by("due_date", "id")
    )
    decorate(rows, today)
    return [o for o in rows if needs_confirmation(o)]


def next_payment(user, today):
    rows = (
        PaymentOccurrence.objects.for_user(user).filter(is_cancelled=False, due_date__gte=today)
        .with_paid().order_by("due_date", "id")
    )
    for occ in rows.iterator():
        decorate([occ], today)
        if occ.settlement_code not in ("PAID", "NONE"):
            return occ
    return None


def forecast(user, today, months=6):
    months = months if months in (3, 6, 12) else 6
    end_year, end_month = scheduling.shift_month(today.year, today.month, months - 1)
    end = scheduling.clamp_day(end_year, end_month, 31)
    payment_services.ensure_occurrences(user, through=end, today=today)
    rows = {}
    for i in range(months):
        y, m = scheduling.shift_month(today.year, today.month, i)
        rows[(y, m)] = {"month": date(y, m, 1), "key": f"{y:04d}-{m:02d}", "fixed": ZERO,
                        "estimated": ZERO, "unknown": 0, "paid": ZERO}
    queryset = (
        PaymentOccurrence.objects.for_user(user)
        .filter(is_cancelled=False, due_date__range=(date(today.year, today.month, 1), end)).with_paid()
    )
    for occ in queryset:
        row = rows[(occ.due_date.year, occ.due_date.month)]
        if occ.expected_amount is None:
            row["unknown"] += 1
        elif occ.amount_type == "ESTIMATED":
            row["estimated"] += occ.expected_amount
        else:
            row["fixed"] += occ.expected_amount
        row["paid"] += occ.paid_total
    result = list(rows.values())
    for row in result:
        row["total"] = row["fixed"] + row["estimated"]
    return result
'''

FILES["reports/views.py"] = r'''
from datetime import date

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Sum
from django.shortcuts import render
from django.utils import timezone

from payments import scheduling
from payments import services as payment_services
from payments.loan_stats import loan_summary
from payments.models import ZERO, Category, Commitment, PaymentConfirmation
from payments.timetable import parse_month

from . import analytics

REPORT_VIEWS = ("summary", "history", "forecast", "loans")


def _month_nav(year, month):
    py, pm = scheduling.shift_month(year, month, -1)
    ny, nm = scheduling.shift_month(year, month, 1)
    return {"month_date": date(year, month, 1), "prev_month": f"{py:04d}-{pm:02d}", "next_month": f"{ny:04d}-{nm:02d}"}


@login_required
def dashboard(request):
    today = timezone.localdate()
    year, month = parse_month(request.GET.get("month"), today)
    last_day = scheduling.clamp_day(year, month, 31)
    payment_services.ensure_occurrences(
        request.user, through=max(last_day, scheduling.default_horizon(today)), today=today,
    )
    data = analytics.dashboard_data(request.user, year, month, today)
    attention = analytics.attention_items(request.user, today)
    now = timezone.now()
    popup = [o for o in attention if not (o.snoozed_until and o.snoozed_until > now)][:3]
    context = {
        "greeting": analytics.greeting(timezone.localtime().hour),
        "data": data,
        "attention": attention[:5],
        "attention_count": len(attention),
        "next_payment": analytics.next_payment(request.user, today),
        "popup_items": popup,
        "popup_ids": ",".join(str(o.pk) for o in popup),
        "is_current": (year, month) == (today.year, today.month),
    }
    context.update(_month_nav(year, month))
    return render(request, "reports/dashboard.html", context)


@login_required
def reports(request):
    today = timezone.localdate()
    view = request.GET.get("view")
    if view not in REPORT_VIEWS:
        view = "summary"
    year, month = parse_month(request.GET.get("month"), today)
    context = {"view": view, "is_current": (year, month) == (today.year, today.month)}
    context.update(_month_nav(year, month))
    if view == "summary":
        last_day = scheduling.clamp_day(year, month, 31)
        payment_services.ensure_occurrences(request.user, through=last_day, today=today)
        context["data"] = analytics.dashboard_data(request.user, year, month, today)
    elif view == "history":
        queryset = PaymentConfirmation.objects.filter(
            user=request.user, paid_on__year=year, paid_on__month=month,
        ).select_related("occurrence")
        context["total"] = queryset.filter(is_reversed=False).aggregate(t=Sum("amount"))["t"] or ZERO
        context["page"] = Paginator(queryset, 50).get_page(request.GET.get("page"))
    elif view == "forecast":
        try:
            months = int(request.GET.get("months", 6))
        except ValueError:
            months = 6
        months = months if months in (3, 6, 12) else 6
        rows = analytics.forecast(request.user, today, months)
        context.update({
            "rows": rows, "months": months,
            "grand_total": sum((r["total"] for r in rows), ZERO),
            "unknown_total": sum(r["unknown"] for r in rows),
        })
    else:
        loans = Commitment.objects.filter(user=request.user, category=Category.LOAN_EMI, is_active=True).order_by("title")
        context["loans"] = [(loan, loan_summary(loan, today)) for loan in loans]
    return render(request, "reports/reports.html", context)
'''

FILES["reports/urls.py"] = r'''
from django.urls import path

from . import views

app_name = "reports"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("reports/", views.reports, name="reports"),
]
'''

# ============================================================== templates
FILES["templates/base_app.html"] = r'''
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
  <link href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css" rel="stylesheet">
  <link rel="stylesheet" href="{% static 'css/tokens.css' %}">
  <link rel="stylesheet" href="{% static 'css/app.css' %}">
  <link rel="stylesheet" href="{% static 'css/app_pages.css' %}">
  <link rel="stylesheet" href="{% static 'css/dashboard.css' %}">
</head>
<body>
{% with section=request.resolver_match.app_name name=request.resolver_match.url_name %}
<div class="pf-shell">
  <aside class="pf-sidebar" aria-label="{% trans 'Main navigation' %}">
    <div class="pf-brand">
      <div class="pf-brand-mark" aria-hidden="true"><i class="bi bi-calendar-check"></i></div>
      <div><div class="pf-brand-name">PFMS</div><div class="pf-brand-tag">{% trans "Plan. Remind. Confirm." %}</div></div>
    </div>
    <nav class="pf-nav">
      <a class="pf-nav-link{% if name == 'dashboard' %} active{% endif %}" href="{% url 'reports:dashboard' %}"><i class="bi bi-house-door"></i><span>{% trans "Home" %}</span></a>
      <a class="pf-nav-link{% if section == 'payments' %} active{% endif %}" href="{% url 'payments:commitment_list' %}"><i class="bi bi-wallet2"></i><span>{% trans "Payments" %}</span></a>
      <a class="pf-nav-link{% if section == 'loans' %} active{% endif %}" href="{% url 'loans:loan_list' %}"><i class="bi bi-bank"></i><span>{% trans "Loans" %}</span></a>
      <a class="pf-nav-link{% if name == 'reports' %} active{% endif %}" href="{% url 'reports:reports' %}"><i class="bi bi-bar-chart"></i><span>{% trans "Reports" %}</span></a>
      <a class="pf-nav-link{% if section == 'reminders' and name != 'notifications' %} active{% endif %}" href="{% url 'reminders:settings' %}"><i class="bi bi-gear"></i><span>{% trans "Settings" %}</span></a>
    </nav>
  </aside>

  <div class="pf-main">
    <header class="pf-topbar">
      <div class="pf-top-brand"><span class="pf-brand-mark sm" aria-hidden="true"><i class="bi bi-calendar-check"></i></span><strong>PFMS</strong></div>
      <div class="pf-top-actions">
        <details class="pf-menu pf-bell">
          <summary class="pf-icon-btn" aria-label="{% trans 'Notifications' %}"><i class="bi bi-bell"></i>{% if pf_unread %}<span class="pf-dot">{{ pf_unread }}</span>{% endif %}</summary>
          <div class="pf-menu-panel pf-bell-panel">
            <div class="pf-menu-name">{% trans "Notifications" %}</div>
            {% for n in pf_recent %}
            <form method="post" action="{% url 'reminders:notification_open' n.pk %}">{% csrf_token %}
              <button type="submit" class="pf-note{% if not n.read_at %} unread{% endif %}"><strong>{{ n.title }}</strong><span>{{ n.created_at|date:"j M, g:i A" }}</span></button>
            </form>
            {% empty %}<p class="pf-muted pf-pad">{% trans "No notifications yet." %}</p>{% endfor %}
            <a class="pf-menu-item pf-menu-link" href="{% url 'reminders:notifications' %}">{% trans "See all" %}</a>
          </div>
        </details>
        <details class="pf-menu">
          <summary class="pf-avatar" aria-label="{% trans 'Account menu' %}">{{ user.first_name|default:"?"|slice:":1"|upper }}</summary>
          <div class="pf-menu-panel">
            <div class="pf-menu-name">{{ user.first_name }}</div>
            <form method="post" action="{% url 'accounts:logout' %}">{% csrf_token %}<button type="submit" class="pf-menu-item"><i class="bi bi-box-arrow-right"></i> {% trans "Sign out" %}</button></form>
          </div>
        </details>
      </div>
    </header>
    <main class="pf-content" id="main">
      {% if messages %}<div class="pf-messages">{% for m in messages %}<div class="pf-alert {% if m.level_tag == 'success' %}pf-alert-success{% elif m.level_tag == 'error' %}pf-alert-error{% else %}pf-alert-info{% endif %}" role="status"><div>{{ m }}</div></div>{% endfor %}</div>{% endif %}
      {% block content %}{% endblock %}
    </main>
  </div>

  <nav class="pf-bottomnav" aria-label="{% trans 'Main navigation' %}">
    <a class="{% if name == 'dashboard' %}active{% endif %}" href="{% url 'reports:dashboard' %}"><i class="bi bi-house-door"></i><span>{% trans "Home" %}</span></a>
    <a class="{% if section == 'payments' %}active{% endif %}" href="{% url 'payments:commitment_list' %}"><i class="bi bi-wallet2"></i><span>{% trans "Payments" %}</span></a>
    <a class="{% if section == 'loans' %}active{% endif %}" href="{% url 'loans:loan_list' %}"><i class="bi bi-bank"></i><span>{% trans "Loans" %}</span></a>
    <a class="{% if name == 'reports' %}active{% endif %}" href="{% url 'reports:reports' %}"><i class="bi bi-bar-chart"></i><span>{% trans "Reports" %}</span></a>
    <a class="{% if section == 'reminders' and name != 'notifications' %}active{% endif %}" href="{% url 'reminders:settings' %}"><i class="bi bi-gear"></i><span>{% trans "Settings" %}</span></a>
  </nav>
</div>
{% endwith %}
<script src="{% static 'js/app.js' %}" defer></script>
{% block scripts %}{% endblock %}
</body>
</html>
'''

FILES["templates/reports/dashboard.html"] = r'''
{% extends "base_app.html" %}{% load i18n static pf_extras %}
{% block title %}{% trans "Home" %}{% endblock %}
{% block content %}
<div class="pf-page-head">
  <div><h1 class="pf-h1">{{ greeting }}, {{ user.first_name|default:user.username }}</h1>
  <p class="pf-muted pf-mb0">{% trans "Here is your payment plan for the month." %}</p></div>
  <a class="btn pf-btn pf-btn-primary pf-btn-inline" href="{% url 'payments:commitment_new' %}"><i class="bi bi-plus-lg"></i> {% trans "Add payment" %}</a>
</div>

<div class="pf-monthnav pf-mb">
  <a class="pf-icon-btn" href="?month={{ prev_month }}" aria-label="{% trans 'Previous month' %}"><i class="bi bi-chevron-left"></i></a>
  <strong>{{ month_date|date:"F Y" }}</strong>
  <a class="pf-icon-btn" href="?month={{ next_month }}" aria-label="{% trans 'Next month' %}"><i class="bi bi-chevron-right"></i></a>
  {% if not is_current %}<a class="pf-link-soft" href="{% url 'reports:dashboard' %}">{% trans "This month" %}</a>{% endif %}
</div>

<div class="pf-stats5">
  <div class="pf-card pf-stat"><span>{% trans "Total scheduled" %}</span><strong>{{ data.tt.totals.scheduled|inr }}</strong>
    {% if data.tt.totals.estimated %}<em>{% blocktrans with e=data.tt.totals.estimated|inr %}includes {{ e }} estimated{% endblocktrans %}</em>{% endif %}</div>
  <div class="pf-card pf-stat"><span>{% trans "Confirmed paid" %}</span><strong class="pf-green">{{ data.tt.totals.paid|inr }}</strong></div>
  <div class="pf-card pf-stat"><span>{% trans "Remaining to confirm" %}</span><strong>{{ data.tt.totals.remaining|inr }}</strong>
    {% if data.tt.totals.unknown_count %}<em>{% blocktrans with n=data.tt.totals.unknown_count %}+ {{ n }} bill(s) with amount to be confirmed{% endblocktrans %}</em>{% endif %}</div>
  <div class="pf-card pf-stat"><span>{% trans "Payments needing attention" %}</span><strong class="{% if attention_count %}pf-red{% endif %}">{{ attention_count }}</strong></div>
  <div class="pf-card pf-stat"><span>{% trans "Next payment" %}</span>
    {% if next_payment %}<strong class="pf-stat-sm">{{ next_payment.title_snapshot }}</strong>
      <em>{{ next_payment.due_date|date:"j M Y" }} · {% if next_payment.expected_amount is None %}{% trans "Amount to be confirmed" %}{% else %}{{ next_payment.remaining|inr }}{% endif %}</em>
    {% else %}<strong class="pf-stat-sm">—</strong>{% endif %}</div>
</div>

<div class="pf-charts">
  <section class="pf-card pf-chart-card" aria-labelledby="tl-title">
    <h2 id="tl-title" class="pf-h2">{% trans "Payment timeline" %}</h2>
    {% if data.chart.days %}
    <div class="pf-filters" role="group" aria-label="{% trans 'Show' %}">
      <button type="button" class="pf-chip active" data-filter="paid" aria-pressed="true"><span class="pf-swatch s-green"></span>{% trans "Paid" %}</button>
      <button type="button" class="pf-chip active" data-filter="needs" aria-pressed="true"><span class="pf-swatch s-red"></span>{% trans "Needs confirmation" %}</button>
      <button type="button" class="pf-chip active" data-filter="upcoming" aria-pressed="true"><span class="pf-swatch s-amber"></span>{% trans "Upcoming" %}</button>
    </div>
    <div class="pf-chart-box"><canvas id="pf-timeline" role="img" aria-label="{% trans 'Payment timeline' %}"></canvas></div>
    <p id="pf-chart-fallback" class="pf-muted" hidden>{% trans "Chart could not be loaded. The details below show the same information." %}</p>
    <div class="pf-dates" role="group" aria-label="{% trans 'Choose a date' %}">
      <button type="button" class="pf-chip active" data-date="all" aria-pressed="true">{% trans "All dates" %}</button>
      {% for d in data.chart.days %}<button type="button" class="pf-chip" data-date="{{ d.date }}" aria-pressed="false">{{ d.label }}</button>{% endfor %}
    </div>
    <h3 class="pf-h3">{% trans "Exact amounts and details" %}</h3>
    <div class="pf-details">
      {% for g in data.tt.groups %}
      <section data-group="{{ g.date|date:'Y-m-d' }}" class="pf-detail-group">
        <div class="pf-daygroup-head"><h4 class="pf-h4">{{ g.date|date:"l, j F" }}</h4><strong>{{ g.scheduled|inr }}</strong></div>
        <div class="pf-list">{% for o in g.items %}<div class="pf-detail-item" data-buckets="{{ o.buckets }}">{% include "payments/_occurrence_row.html" with o=o show_seq=True %}</div>{% endfor %}</div>
      </section>
      {% endfor %}
    </div>
    {% else %}
    <div class="pf-empty"><i class="bi bi-bar-chart" aria-hidden="true"></i><p class="pf-muted">{% trans "No payments are scheduled for this month." %}</p></div>
    {% endif %}
  </section>

  <section class="pf-card pf-chart-card" aria-labelledby="bd-title">
    <h2 id="bd-title" class="pf-h2">{% trans "Payment breakdown" %}</h2>
    {% if data.categories %}
    <div class="pf-doughnut-box"><canvas id="pf-doughnut" role="img" aria-label="{% trans 'Payment breakdown' %}"></canvas></div>
    <ul class="pf-cats">
      {% for c in data.categories %}
      <li class="pf-cat" data-cat-index="{{ forloop.counter0 }}" tabindex="0">
        <span class="pf-row-icon" style="background: {{ c.color }}; color: {{ c.text }}"><i class="bi bi-{{ c.icon }}" aria-hidden="true"></i></span>
        <span class="pf-cat-main"><strong>{{ c.name }}</strong>
          <span class="pf-progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{{ c.paid_percent }}"><span style="width: {{ c.paid_percent }}%"></span></span>
          <small>{% blocktrans with p=c.paid|inr %}{{ p }} paid{% endblocktrans %}</small></span>
        <span class="pf-cat-nums"><strong>{{ c.amount|inr }}</strong><small>{% if c.percent == 0 %}&lt;1{% else %}{{ c.percent }}{% endif %}%</small></span>
      </li>
      {% endfor %}
    </ul>
    <div class="pf-cat-total"><span>{% trans "Monthly total" %}</span><strong>{{ data.total|inr }}</strong></div>
    {% else %}
    <div class="pf-empty"><i class="bi bi-pie-chart" aria-hidden="true"></i><p class="pf-muted">{% trans "No payments are scheduled for this month." %}</p></div>
    {% endif %}
  </section>
</div>

<section class="pf-section">
  <h2 class="pf-h2">{% trans "Needs your confirmation" %}</h2>
  {% if attention %}
  <div class="pf-card pf-list">{% for o in attention %}{% include "payments/_occurrence_row.html" with o=o %}{% endfor %}</div>
  {% if attention_count > 5 %}<p class="pf-muted"><a class="pf-link" href="{% url 'payments:commitment_list' %}">{% trans "Payments" %}</a></p>{% endif %}
  {% else %}<div class="pf-card pf-empty"><p class="pf-muted pf-mb0">{% trans "Nothing needs your attention right now." %}</p></div>{% endif %}
</section>

{% if popup_items %}
<dialog id="pf-popup" class="pf-dialog" data-ids="{{ popup_ids }}" aria-labelledby="pf-popup-title">
  <h2 id="pf-popup-title" class="pf-h2">{% trans "Did you make these payments?" %}</h2>
  {% for o in popup_items %}
  <div class="pf-popup-item">
    <div><strong>{{ o.title_snapshot }}</strong>
      <div class="pf-row-sub">{{ o.due_date|date:"j M Y" }} {% include "payments/_status_badge.html" with status=o.status %}</div>
      <div class="pf-amount">{% if o.expected_amount is None %}{% trans "Amount to be confirmed" %}{% else %}{{ o.remaining|inr }}{% endif %}</div></div>
    <form method="post" action="{% url 'reminders:snooze' o.pk %}" class="pf-popup-actions">
      {% csrf_token %}<input type="hidden" name="next" value="{{ request.get_full_path }}">
      <a class="btn pf-btn pf-btn-primary pf-btn-inline" href="{% url 'payments:occurrence_detail' o.pk %}">{% trans "Confirm now" %}</a>
      <button type="submit" name="when" value="1h" class="btn pf-btn pf-btn-secondary pf-btn-inline">{% trans "Remind me in 1 hour" %}</button>
      <button type="submit" name="when" value="tomorrow" class="btn pf-btn pf-btn-secondary pf-btn-inline">{% trans "Remind me tomorrow" %}</button>
    </form>
  </div>
  {% endfor %}
  <button type="button" class="btn pf-btn pf-btn-secondary" data-close>{% trans "Close" %}</button>
</dialog>
{% endif %}

{{ data.chart|json_script:"pf-chart-data" }}
{% endblock %}
{% block scripts %}
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js" defer></script>
<script src="{% static 'js/dashboard.js' %}" defer></script>
{% endblock %}
'''

FILES["templates/reports/reports.html"] = r'''
{% extends "base_app.html" %}{% load i18n pf_extras %}
{% block title %}{% trans "Reports" %}{% endblock %}
{% block content %}
<div class="pf-page-head">
  <h1 class="pf-h1">{% trans "Reports" %}</h1>
  {% if view == "summary" or view == "history" %}
  <div class="pf-monthnav">
    <a class="pf-icon-btn" href="?view={{ view }}&month={{ prev_month }}" aria-label="{% trans 'Previous month' %}"><i class="bi bi-chevron-left"></i></a>
    <strong>{{ month_date|date:"F Y" }}</strong>
    <a class="pf-icon-btn" href="?view={{ view }}&month={{ next_month }}" aria-label="{% trans 'Next month' %}"><i class="bi bi-chevron-right"></i></a>
    {% if not is_current %}<a class="pf-link-soft" href="?view={{ view }}">{% trans "This month" %}</a>{% endif %}
  </div>
  {% endif %}
</div>
<nav class="pf-chips pf-chips-top" aria-label="{% trans 'Reports' %}">
  <a class="pf-chip{% if view == 'summary' %} active{% endif %}" href="?view=summary">{% trans "Summary" %}</a>
  <a class="pf-chip{% if view == 'history' %} active{% endif %}" href="?view=history">{% trans "Confirmed payments" %}</a>
  <a class="pf-chip{% if view == 'forecast' %} active{% endif %}" href="?view=forecast">{% trans "Forecast" %}</a>
  <a class="pf-chip{% if view == 'loans' %} active{% endif %}" href="?view=loans">{% trans "Loan progress" %}</a>
</nav>

{% if view == "summary" %}
<div class="pf-stats">
  <div class="pf-card pf-stat"><span>{% trans "Total scheduled" %}</span><strong>{{ data.tt.totals.scheduled|inr }}</strong>{% if data.tt.totals.estimated %}<em>{% blocktrans with e=data.tt.totals.estimated|inr %}includes {{ e }} estimated{% endblocktrans %}</em>{% endif %}</div>
  <div class="pf-card pf-stat"><span>{% trans "Confirmed paid" %}</span><strong class="pf-green">{{ data.tt.totals.paid|inr }}</strong></div>
  <div class="pf-card pf-stat"><span>{% trans "Remaining to confirm" %}</span><strong>{{ data.tt.totals.remaining|inr }}</strong>{% if data.tt.totals.unknown_count %}<em>{% blocktrans with n=data.tt.totals.unknown_count %}+ {{ n }} bill(s) with amount to be confirmed{% endblocktrans %}</em>{% endif %}</div>
</div>

<section class="pf-section"><h2 class="pf-h2">{% trans "Date-wise payments" %}</h2>
  {% if data.tt.groups %}
  <div class="pf-card table-responsive"><table class="pf-table">
    <thead><tr><th>{% trans "Date" %}</th><th>{% trans "Payments" %}</th><th class="n">{% trans "Scheduled" %}</th><th class="n">{% trans "Needed by date" %}</th><th class="n">{% trans "Confirmed paid" %}</th><th class="n">{% trans "Remaining" %}</th></tr></thead>
    <tbody>{% for g in data.tt.groups %}<tr><td>{{ g.date|date:"j M Y" }}</td><td>{{ g.items|length }}</td><td class="n">{{ g.scheduled|inr }}</td><td class="n">{{ g.cumulative|inr }}</td><td class="n">{{ g.paid|inr }}</td><td class="n">{{ g.remaining|inr }}</td></tr>{% endfor %}</tbody>
  </table></div>
  {% else %}<div class="pf-card pf-empty"><p class="pf-muted pf-mb0">{% trans "No payments are scheduled for this month." %}</p></div>{% endif %}
</section>

{% if data.categories %}
<section class="pf-section"><h2 class="pf-h2">{% trans "Category breakdown" %}</h2>
  <div class="pf-card table-responsive"><table class="pf-table">
    <thead><tr><th>{% trans "Type" %}</th><th class="n">{% trans "Scheduled" %}</th><th class="n">%</th><th class="n">{% trans "Confirmed paid" %}</th></tr></thead>
    <tbody>{% for c in data.categories %}<tr><td><i class="bi bi-{{ c.icon }}" aria-hidden="true"></i> {{ c.name }}</td><td class="n">{{ c.amount|inr }}</td><td class="n">{% if c.percent == 0 %}&lt;1{% else %}{{ c.percent }}{% endif %}%</td><td class="n">{{ c.paid|inr }}</td></tr>{% endfor %}</tbody>
  </table></div>
</section>
{% endif %}

{% if data.tt.previous.items %}
<section class="pf-section"><h2 class="pf-h2">{% trans "Earlier payments not yet confirmed" %}</h2>
  <p class="pf-muted">{% blocktrans with r=data.tt.previous.remaining_total|inr %}{{ r }} from earlier months. This is kept separate from this month's totals.{% endblocktrans %}</p>
  <div class="pf-card pf-list">{% for o in data.tt.previous.items %}{% include "payments/_occurrence_row.html" with o=o %}{% endfor %}</div>
</section>
{% endif %}

{% elif view == "history" %}
<div class="pf-card pf-stat pf-mb"><span>{% trans "Total confirmed this month" %}</span><strong class="pf-green">{{ total|inr }}</strong></div>
{% if page.object_list %}
<div class="pf-card table-responsive"><table class="pf-table">
  <thead><tr><th>{% trans "Date paid" %}</th><th>{% trans "Payment" %}</th><th class="n">{% trans "Amount" %}</th><th>{% trans "Note" %}</th></tr></thead>
  <tbody>{% for c in page %}<tr{% if c.is_reversed %} class="is-reversed"{% endif %}><td>{{ c.paid_on|date:"j M Y" }}</td>
    <td><a class="pf-link" href="{% url 'payments:occurrence_detail' c.occurrence_id %}">{{ c.occurrence.title_snapshot }}</a>{% if c.is_reversed %} <span class="pf-badge pf-tone-grey">{% trans "Undone" %}</span>{% endif %}</td>
    <td class="n">{{ c.amount|inr }}</td><td>{{ c.note }}</td></tr>{% endfor %}</tbody>
</table></div>
{% if page.has_other_pages %}<div class="pf-actions pf-section">
  {% if page.has_previous %}<a class="btn pf-btn pf-btn-secondary pf-btn-inline" href="?view=history&month={{ month_date|date:'Y-m' }}&page={{ page.previous_page_number }}">‹</a>{% endif %}
  <span class="pf-muted">{{ page.number }} / {{ page.paginator.num_pages }}</span>
  {% if page.has_next %}<a class="btn pf-btn pf-btn-secondary pf-btn-inline" href="?view=history&month={{ month_date|date:'Y-m' }}&page={{ page.next_page_number }}">›</a>{% endif %}
</div>{% endif %}
{% else %}<div class="pf-card pf-empty"><p class="pf-muted pf-mb0">{% trans "No confirmed payments in this month." %}</p></div>{% endif %}

{% elif view == "forecast" %}
<nav class="pf-chips" aria-label="{% trans 'Forecast' %}">
  <a class="pf-chip{% if months == 3 %} active{% endif %}" href="?view=forecast&months=3">{% trans "Next 3 months" %}</a>
  <a class="pf-chip{% if months == 6 %} active{% endif %}" href="?view=forecast&months=6">{% trans "Next 6 months" %}</a>
  <a class="pf-chip{% if months == 12 %} active{% endif %}" href="?view=forecast&months=12">{% trans "Next 12 months" %}</a>
</nav>
<p class="pf-muted">{% trans "Forecasts include only amounts you have entered. Bills with unknown amounts are counted but never added to totals." %}</p>
<div class="pf-card table-responsive"><table class="pf-table">
  <thead><tr><th>{% trans "Month" %}</th><th class="n">{% trans "Fixed or actual amount" %}</th><th class="n">{% trans "Estimated amount" %}</th><th class="n">{% trans "Total expected" %}</th><th class="n">{% trans "Bills with amount to be confirmed" %}</th><th class="n">{% trans "Confirmed paid" %}</th></tr></thead>
  <tbody>{% for r in rows %}<tr><td><a class="pf-link" href="?view=summary&month={{ r.key }}">{{ r.month|date:"F Y" }}</a></td><td class="n">{{ r.fixed|inr }}</td><td class="n">{{ r.estimated|inr }}</td><td class="n"><strong>{{ r.total|inr }}</strong></td><td class="n">{{ r.unknown }}</td><td class="n">{{ r.paid|inr }}</td></tr>{% endfor %}</tbody>
  <tfoot><tr><td>{% trans "Total expected" %}</td><td></td><td></td><td class="n"><strong>{{ grand_total|inr }}</strong></td><td class="n">{{ unknown_total }}</td><td></td></tr></tfoot>
</table></div>

{% else %}
{% if loans %}
<div class="pf-grid">{% for loan, s in loans %}{% include "loans/_loan_card.html" %}{% endfor %}</div>
<p class="pf-muted">{% trans "Figures count scheduled installments only. They are not your outstanding loan balance." %}</p>
{% else %}<div class="pf-card pf-empty"><i class="bi bi-bank" aria-hidden="true"></i><h2 class="pf-h2">{% trans "No loans yet" %}</h2></div>{% endif %}
{% endif %}
{% endblock %}
'''

FILES["templates/reminders/_check.html"] = r'''
<div class="mb-2"><label class="pf-check" for="{{ field.id_for_label }}">{{ field }} <span>{{ field.label }}</span></label>
{% for error in field.errors %}<div class="pf-error" role="alert">{{ error }}</div>{% endfor %}</div>
'''

FILES["templates/reminders/_rules_fields.html"] = r'''
{% load i18n %}
{% include "accounts/_form_errors.html" %}
{% include "accounts/_field.html" with field=form.days_before %}
{% include "reminders/_check.html" with field=form.remind_on_due_day %}
<div class="row g-3 mt-1">
  <div class="col-sm-6">{% include "accounts/_field.html" with field=form.overdue_first_day %}</div>
  <div class="col-sm-6">{% include "accounts/_field.html" with field=form.overdue_repeat_days %}</div>
</div>
<p class="pf-label">{% trans "Where to send reminders" %}</p>
{% include "reminders/_check.html" with field=form.in_app %}
{% include "reminders/_check.html" with field=form.email %}
{% include "reminders/_check.html" with field=form.sms %}
'''

FILES["templates/reminders/settings.html"] = r'''
{% extends "base_app.html" %}{% load i18n %}
{% block title %}{% trans "Settings" %}{% endblock %}
{% block content %}
<div class="pf-page-head"><h1 class="pf-h1">{% trans "Settings" %}</h1></div>

<section class="pf-card pf-form pf-section">
  <h2 class="pf-h2">{% trans "Your profile" %}</h2>
  <form method="post" action="{% url 'reminders:settings_profile' %}" novalidate data-once>
    {% csrf_token %}
    {% include "accounts/_form_errors.html" with form=profile_form %}
    {% include "accounts/_field.html" with field=profile_form.full_name %}
    {% include "accounts/_field.html" with field=profile_form.language %}
    <button type="submit" class="btn pf-btn pf-btn-primary pf-btn-inline">{% trans "Save changes" %}</button>
  </form>
</section>

<section class="pf-card pf-form pf-section">
  <h2 class="pf-h2">{% trans "Reminder rules" %}</h2>
  <form method="post" action="{% url 'reminders:settings_reminders' %}" novalidate data-once>
    {% csrf_token %}
    {% include "reminders/_rules_fields.html" with form=rules_form %}
    <button type="submit" class="btn pf-btn pf-btn-primary pf-btn-inline">{% trans "Save changes" %}</button>
  </form>
</section>

<section class="pf-card pf-form pf-section">
  <h2 class="pf-h2">{% trans "Run reminders now" %}</h2>
  <p class="pf-muted">{% trans "Reminders are created when you open PFMS and when you run python manage.py process_reminders. Background reminders work only while a scheduler or that command is running on this computer." %}</p>
  <p class="pf-muted">{% trans "Local demo mode: emails are saved in the sent_emails folder, and SMS messages are written to sent_sms/sms_log.txt and printed in the server terminal." %}</p>
  <p class="pf-muted">{% if last_run %}{% blocktrans with t=last_run.ran_at|date:"j M Y, g:i A" %}Last reminder run: {{ t }}{% endblocktrans %}{% else %}{% trans "No reminder run recorded yet." %}{% endif %}</p>
  <form method="post" action="{% url 'reminders:process_now' %}" data-once>{% csrf_token %}<button type="submit" class="btn pf-btn pf-btn-secondary pf-btn-inline"><i class="bi bi-bell"></i> {% trans "Run reminders now" %}</button></form>
</section>

<section class="pf-section">
  <h2 class="pf-h2">{% trans "Reminders for each payment" %}</h2>
  {% if commitments %}
  <div class="pf-card pf-list">
    {% for c in commitments %}
    <a class="pf-row" href="{% url 'reminders:commitment_reminders' c.pk %}"><span class="pf-row-main"><span class="pf-row-title">{{ c.title }}</span>
      <span class="pf-row-sub">{% if c.pk in custom %}{% trans "Custom rules" %}{% else %}{% trans "Using default rules" %}{% endif %}</span></span>
      <span class="pf-muted">{% trans "Customize" %} <i class="bi bi-chevron-right"></i></span></a>
    {% endfor %}
  </div>
  {% else %}<div class="pf-card pf-empty"><p class="pf-muted pf-mb0">{% trans "No payments yet" %}</p></div>{% endif %}
</section>
{% endblock %}
'''

FILES["templates/reminders/commitment_settings.html"] = r'''
{% extends "base_app.html" %}{% load i18n %}
{% block title %}{{ c.title }}{% endblock %}
{% block content %}
<a class="pf-back" href="{% url 'reminders:settings' %}"><i class="bi bi-arrow-left"></i> {% trans "Settings" %}</a>
<div class="pf-page-head"><h1 class="pf-h1">{{ c.title }}</h1></div>
<section class="pf-card pf-form">
  <h2 class="pf-h2">{% trans "Reminder rules" %}</h2>
  <form method="post" novalidate data-once>
    {% csrf_token %}
    {% include "reminders/_rules_fields.html" %}
    <button type="submit" class="btn pf-btn pf-btn-primary pf-btn-inline">{% trans "Save changes" %}</button>
  </form>
  {% if has_custom %}
  <form method="post" action="{% url 'reminders:commitment_reminders_reset' c.pk %}" class="pf-section" data-once>{% csrf_token %}
    <button type="submit" class="btn pf-btn pf-btn-secondary pf-btn-inline">{% trans "Use default rules" %}</button></form>
  {% endif %}
</section>
{% endblock %}
'''

FILES["templates/reminders/notification_list.html"] = r'''
{% extends "base_app.html" %}{% load i18n %}
{% block title %}{% trans "Notifications" %}{% endblock %}
{% block content %}
<div class="pf-page-head"><h1 class="pf-h1">{% trans "Notifications" %}</h1>
  <form method="post" action="{% url 'reminders:notifications_read_all' %}">{% csrf_token %}<button type="submit" class="btn pf-btn pf-btn-secondary pf-btn-inline">{% trans "Mark all as read" %}</button></form></div>
{% if page.object_list %}
<div class="pf-card pf-list">
  {% for n in page %}
  <form method="post" action="{% url 'reminders:notification_open' n.pk %}">{% csrf_token %}
    <button type="submit" class="pf-row pf-note-row{% if not n.read_at %} unread{% endif %}">
      <span class="pf-row-icon"><i class="bi bi-bell{% if not n.read_at %}-fill{% endif %}" aria-hidden="true"></i></span>
      <span class="pf-row-main"><span class="pf-row-title">{{ n.title }}</span><span class="pf-row-sub">{{ n.message }}</span></span>
      <span class="pf-muted">{{ n.created_at|date:"j M, g:i A" }}</span>
    </button>
  </form>
  {% endfor %}
</div>
{% if page.has_other_pages %}<div class="pf-actions pf-section">
  {% if page.has_previous %}<a class="btn pf-btn pf-btn-secondary pf-btn-inline" href="?page={{ page.previous_page_number }}">‹</a>{% endif %}
  <span class="pf-muted">{{ page.number }} / {{ page.paginator.num_pages }}</span>
  {% if page.has_next %}<a class="btn pf-btn pf-btn-secondary pf-btn-inline" href="?page={{ page.next_page_number }}">›</a>{% endif %}
</div>{% endif %}
{% else %}<div class="pf-card pf-empty"><i class="bi bi-bell" aria-hidden="true"></i><p class="pf-muted pf-mb0">{% trans "No notifications yet." %}</p></div>{% endif %}
{% endblock %}
'''

# ================================================================= static
FILES["static/css/dashboard.css"] = r'''
[hidden] { display: none !important; }
@media (min-width: 1200px) { .pf-content { max-width: 1280px; } }
.pf-mb { margin-bottom: 16px; }
.pf-red { color: var(--pf-red); }
.pf-h3 { font-size: 1rem; font-weight: 800; margin: 22px 0 8px; }
.pf-h4 { font-size: .95rem; font-weight: 800; margin: 0; }
.pf-chips-top { margin-top: 0; margin-bottom: 14px; }

.pf-bell summary { list-style: none; position: relative; cursor: pointer; }
.pf-bell summary::-webkit-details-marker { display: none; }
.pf-dot { position: absolute; top: -5px; right: -5px; min-width: 20px; height: 20px; padding: 0 5px; border-radius: 10px; background: var(--pf-red); color: #fff; font-size: .72rem; font-weight: 800; display: grid; place-items: center; }
.pf-bell-panel { width: min(340px, 88vw); max-height: 70vh; overflow: auto; }
.pf-bell-panel form { margin: 0; }
.pf-note { width: 100%; text-align: left; border: 0; background: transparent; border-radius: 10px; padding: 10px; display: flex; flex-direction: column; gap: 2px; color: var(--pf-charcoal); min-height: 52px; }
.pf-note:hover { background: var(--pf-bg); }
.pf-note.unread strong::before { content: ""; display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: var(--pf-red); margin-right: 6px; }
.pf-note span { color: var(--pf-muted); font-size: .8rem; }
.pf-menu-link { display: flex; align-items: center; text-decoration: none; font-weight: 700; }
.pf-note-row { width: 100%; border: 0; background: transparent; text-align: left; }
.pf-note-row.unread { background: var(--pf-amber-pale); }

.pf-stats5 { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 14px; margin-bottom: 18px; }
.pf-stat-sm { font-size: 1.15rem !important; }
.pf-charts { display: grid; grid-template-columns: minmax(0, 1fr); gap: 18px; align-items: start; }
@media (min-width: 1200px) { .pf-charts { grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr); } }
.pf-filters, .pf-dates { display: flex; flex-wrap: wrap; gap: 8px; margin: 8px 0; }
.pf-dates { overflow-x: auto; flex-wrap: nowrap; padding-bottom: 4px; }
.pf-filters .pf-chip, .pf-dates .pf-chip { gap: 8px; font-family: inherit; }
.pf-swatch { width: 12px; height: 12px; border-radius: 4px; display: inline-block; }
.s-green { background: #15803D; } .s-red { background: #DC2626; } .s-amber { background: #D97706; }
.pf-chip:not(.active) .pf-swatch { opacity: .35; }
.pf-chart-box { position: relative; height: 300px; margin-top: 6px; }
.pf-doughnut-box { position: relative; height: 330px; }
.pf-detail-group { margin-bottom: 12px; }
.pf-detail-item + .pf-detail-item { border-top: 1px solid var(--pf-border); }
.pf-detail-group .pf-list { padding: 0; }

.pf-cats { list-style: none; padding: 0; margin: 14px 0 0; display: flex; flex-direction: column; gap: 8px; }
.pf-cat { display: flex; align-items: center; gap: 12px; padding: 10px; border-radius: 12px; border: 1px solid transparent; }
.pf-cat:hover, .pf-cat.is-active, .pf-cat:focus-visible { background: var(--pf-bg); border-color: var(--pf-border); outline: none; }
.pf-cat-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.pf-cat-main small, .pf-cat-nums small { color: var(--pf-muted); }
.pf-cat-nums { text-align: right; display: flex; flex-direction: column; }
.pf-cat-total { display: flex; justify-content: space-between; align-items: center; padding: 14px 10px 0; margin-top: 8px; border-top: 1px solid var(--pf-border); font-size: 1.1rem; }

.pf-dialog { border: 0; border-radius: 18px; padding: 22px; max-width: 520px; width: calc(100% - 32px); box-shadow: 0 20px 60px rgba(32, 38, 36, .3); }
.pf-dialog::backdrop { background: rgba(32, 38, 36, .45); }
.pf-popup-item { padding: 12px 0; border-top: 1px solid var(--pf-border); }
.pf-popup-actions { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 0; }

.pf-table { width: 100%; border-collapse: collapse; font-size: .95rem; }
.pf-table th, .pf-table td { padding: 10px 12px; border-bottom: 1px solid var(--pf-border); text-align: left; white-space: nowrap; }
.pf-table th { color: var(--pf-muted); font-weight: 700; font-size: .85rem; }
.pf-table .n { text-align: right; }
.pf-table tfoot td { border-bottom: 0; font-weight: 700; }
.pf-table tr.is-reversed { opacity: .55; }
'''

FILES["static/js/dashboard.js"] = r'''
(function () {
  var node = document.getElementById("pf-chart-data");
  if (!node) { return; }
  var data = JSON.parse(node.textContent);
  var font = getComputedStyle(document.body).fontFamily;
  var nf = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });
  function rupees(v) { return "\u20B9" + nf.format(v); }
  function trim(n) { return String(Math.round(n * 100) / 100); }
  function short(v) {
    if (v >= 100000) { return trim(v / 100000) + "L"; }
    if (v >= 1000) { return trim(v / 1000) + "K"; }
    return String(v);
  }

  // Confirmation popup (re-opens after 4 hours or when the list of payments changes).
  var dialog = document.getElementById("pf-popup");
  if (dialog && typeof dialog.showModal === "function") {
    var ids = dialog.getAttribute("data-ids");
    var seen = null;
    try { seen = JSON.parse(sessionStorage.getItem("pfms-popup") || "null"); } catch (e) { seen = null; }
    if (!seen || seen.ids !== ids || Date.now() - seen.at > 4 * 3600 * 1000) { dialog.showModal(); }
    dialog.addEventListener("close", function () {
      try { sessionStorage.setItem("pfms-popup", JSON.stringify({ ids: ids, at: Date.now() })); } catch (e) { /* ignore */ }
    });
    dialog.querySelectorAll("[data-close]").forEach(function (b) { b.addEventListener("click", function () { dialog.close(); }); });
  }

  var state = { date: "all", show: { paid: true, needs: true, upcoming: true } };
  var groups = document.querySelectorAll("[data-group]");
  function applyDetails() {
    groups.forEach(function (group) {
      var dateOk = state.date === "all" || group.getAttribute("data-group") === state.date;
      var any = false;
      group.querySelectorAll("[data-buckets]").forEach(function (item) {
        var b = item.getAttribute("data-buckets").split(" ");
        var visible = b.indexOf("always") !== -1 || b.some(function (k) { return state.show[k]; });
        item.hidden = !visible;
        if (visible) { any = true; }
      });
      group.hidden = !(dateOk && any);
    });
  }

  var timeline = null;
  var canvas = document.getElementById("pf-timeline");
  if (canvas) {
    if (typeof window.Chart === "undefined") {
      var fb = document.getElementById("pf-chart-fallback");
      if (fb) { fb.hidden = false; }
      canvas.parentNode.hidden = true;
    } else {
      var keys = ["paid", "needs", "upcoming"];
      var colors = { paid: "#15803D", needs: "#DC2626", upcoming: "#D97706" };
      var labels = data.days.map(function (d) { return d.label; });
      var series = function (key) {
        return data.days.map(function (d) { return state.date === "all" || state.date === d.date ? d[key] : 0; });
      };
      var track = {
        id: "track",
        beforeDatasetsDraw: function (chart) {
          var ctx = chart.ctx, area = chart.chartArea, x = chart.scales.x;
          var cat = x.width / labels.length;
          var w = Math.min(cat * 0.6, 44);
          ctx.save();
          ctx.fillStyle = "#EEF0F3";
          labels.forEach(function (_l, i) {
            var cx = x.getPixelForValue(i);
            ctx.beginPath();
            if (ctx.roundRect) { ctx.roundRect(cx - w / 2, area.top, w, area.bottom - area.top, 10); }
            else { ctx.rect(cx - w / 2, area.top, w, area.bottom - area.top); }
            ctx.fill();
          });
          ctx.restore();
        }
      };
      timeline = new Chart(canvas, {
        type: "bar",
        data: {
          labels: labels,
          datasets: keys.map(function (key) {
            return { label: data.labels[key], data: series(key), backgroundColor: colors[key], borderRadius: 8,
                     borderSkipped: false, barPercentage: 0.6, categoryPercentage: 1, maxBarThickness: 44 };
          })
        },
        options: {
          responsive: true, maintainAspectRatio: false, animation: { duration: 250 },
          scales: {
            x: { stacked: true, grid: { display: false }, ticks: { color: "#64748B", font: { family: font } } },
            y: { stacked: true, min: 0, max: data.axisMax, border: { display: false }, grid: { color: "#EEF0F3" },
                 ticks: { stepSize: data.step, color: "#64748B", font: { family: font }, callback: function (v) { return short(v); } } }
          },
          plugins: {
            legend: { display: false },
            tooltip: { callbacks: { label: function (c) { return c.dataset.label + ": " + rupees(c.raw); } } }
          }
        },
        plugins: [track]
      });
    }
  }

  function refresh() {
    if (timeline) {
      ["paid", "needs", "upcoming"].forEach(function (key, i) {
        timeline.data.datasets[i].data = data.days.map(function (d) { return state.date === "all" || state.date === d.date ? d[key] : 0; });
        timeline.setDatasetVisibility(i, state.show[key]);
      });
      timeline.update();
    }
    applyDetails();
  }

  document.querySelectorAll("[data-filter]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var key = btn.getAttribute("data-filter");
      state.show[key] = !state.show[key];
      btn.classList.toggle("active", state.show[key]);
      btn.setAttribute("aria-pressed", state.show[key] ? "true" : "false");
      refresh();
    });
  });
  var dateButtons = document.querySelectorAll("[data-date]");
  dateButtons.forEach(function (btn) {
    btn.addEventListener("click", function () {
      state.date = btn.getAttribute("data-date");
      dateButtons.forEach(function (other) {
        var on = other === btn;
        other.classList.toggle("active", on);
        other.setAttribute("aria-pressed", on ? "true" : "false");
      });
      refresh();
    });
  });
  applyDetails();

  // Category doughnut
  var dcanvas = document.getElementById("pf-doughnut");
  if (dcanvas && typeof window.Chart !== "undefined" && data.categories.length) {
    var cats = data.categories;
    var rows = document.querySelectorAll("[data-cat-index]");
    var doughnut;
    var elevate = {
      id: "elevate",
      beforeDatasetDraw: function (chart) {
        var ctx = chart.ctx; ctx.save();
        ctx.shadowColor = "rgba(32, 38, 36, .30)"; ctx.shadowBlur = 18; ctx.shadowOffsetY = 10;
      },
      afterDatasetDraw: function (chart) { chart.ctx.restore(); }
    };
    var inside = {
      id: "arcLabels",
      afterDatasetsDraw: function (chart) {
        var ctx = chart.ctx, meta = chart.getDatasetMeta(0);
        ctx.save(); ctx.textAlign = "center"; ctx.textBaseline = "middle";
        meta.data.forEach(function (arc, i) {
          var c = cats[i];
          if (c.share < 0.12) { return; }  // small segments: see tooltip and the list below
          var p = arc.tooltipPosition(), lines = [c.name, c.percent + "%"];
          if (c.share >= 0.2) { lines.splice(1, 0, "\u20B9" + short(c.amount)); }
          ctx.fillStyle = c.text; ctx.font = "700 11px " + font;
          var y = p.y - ((lines.length - 1) * 7);
          lines.forEach(function (line, k) { ctx.fillText(line, p.x, y + k * 14); });
        });
        ctx.restore();
      }
    };
    var center = {
      id: "centerText",
      afterDraw: function (chart) {
        var arc = chart.getDatasetMeta(0).data[0]; if (!arc) { return; }
        var ctx = chart.ctx; ctx.save(); ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillStyle = "#64748B"; ctx.font = "600 12px " + font; ctx.fillText(data.labels.total, arc.x, arc.y - 14);
        ctx.fillStyle = "#202624"; ctx.font = "800 20px " + font; ctx.fillText(data.totalLabel, arc.x, arc.y + 10);
        ctx.restore();
      }
    };
    doughnut = new Chart(dcanvas, {
      type: "doughnut",
      data: { labels: cats.map(function (c) { return c.name; }),
              datasets: [{ data: cats.map(function (c) { return c.amount; }), backgroundColor: cats.map(function (c) { return c.color; }),
                           borderColor: "#FFFFFF", borderWidth: 3, hoverOffset: 8 }] },
      options: {
        responsive: true, maintainAspectRatio: false, cutout: "58%", layout: { padding: 14 }, animation: { duration: 250 },
        plugins: { legend: { display: false },
                   tooltip: { callbacks: { label: function (c) { var k = cats[c.dataIndex]; return c.label + ": " + rupees(k.amount) + " (" + k.percent + "%)"; } } } },
        onHover: function (_e, active) {
          var idx = active.length ? active[0].index : -1;
          rows.forEach(function (r, k) { r.classList.toggle("is-active", k === idx); });
        }
      },
      plugins: [elevate, inside, center]
    });
    function highlight(i) {
      var els = i === null ? [] : [{ datasetIndex: 0, index: i }];
      doughnut.setActiveElements(els);
      doughnut.tooltip.setActiveElements(els, { x: doughnut.width / 2, y: doughnut.height / 2 });
      doughnut.update();
      rows.forEach(function (r, k) { r.classList.toggle("is-active", k === i); });
    }
    rows.forEach(function (row, i) {
      row.addEventListener("mouseenter", function () { highlight(i); });
      row.addEventListener("focus", function () { highlight(i); });
      row.addEventListener("mouseleave", function () { highlight(null); });
      row.addEventListener("blur", function () { highlight(null); });
    });
  }
})();
'''

# ================================================================== tests
FILES["reminders/tests.py"] = r'''
import contextlib
import io
import tempfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from django.core import mail
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Profile
from payments import services as pay
from payments.testutils import make_commitment, make_user

from .models import Notification, ReminderRun, ReminderSetting
from .services import Rules, latest_slot, process_user


def at(year, month, day, hour=10):
    return timezone.make_aware(datetime(year, month, day, hour, 0))


class SlotTests(SimpleTestCase):
    def test_default_schedule(self):
        rules = Rules()
        expected = {-8: None, -7: -7, -5: -7, -3: -3, -2: -3, -1: -1, 0: 0, 1: 1, 2: 1, 3: 1, 4: 4, 6: 4, 7: 7, 10: 10}
        for offset, slot in expected.items():
            self.assertEqual(latest_slot(offset, rules), slot, offset)

    def test_custom_schedule(self):
        rules = Rules(days_before=(), remind_on_due_day=False, overdue_first_day=2, overdue_repeat_days=5)
        self.assertIsNone(latest_slot(1, rules))
        self.assertEqual([latest_slot(o, rules) for o in (2, 6, 7, 12)], [2, 2, 7, 12])


class ProcessTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")
        self.rent = make_commitment(self.user, today=date(2025, 6, 1), title="Rent",
                                    start_date=date(2025, 6, 20), due_day=20, amount=Decimal("10000"))
        self.occ = self.rent.occurrences.get(due_date=date(2025, 6, 20))

    def count(self, **kw):
        return Notification.objects.filter(user=self.user, **kw).count()

    def test_nothing_before_the_window(self):
        self.assertEqual(process_user(self.user, now=at(2025, 6, 12)), 0)

    def test_same_slot_is_never_duplicated(self):
        self.assertEqual(process_user(self.user, now=at(2025, 6, 13)), 1)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 13, 15)), 0)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 14)), 0)
        note = Notification.objects.get()
        self.assertEqual((note.offset_days, note.channel, note.delivery_status), (-7, "IN_APP", "SENT"))

    def test_default_schedule_over_time(self):
        steps = [(13, 1), (17, 2), (19, 3), (20, 4), (21, 5), (22, 5), (23, 5), (24, 6), (27, 7)]
        for day, total in steps:
            process_user(self.user, now=at(2025, 6, day))
            self.assertEqual(self.count(), total, day)

    def test_missed_runs_create_only_the_latest_reminder(self):
        self.assertEqual(process_user(self.user, now=at(2025, 6, 30)), 1)
        self.assertEqual(Notification.objects.get().offset_days, 10)

    def test_paid_payment_gets_no_reminder_but_partial_does(self):
        pay.confirm_payment(self.user, self.occ.pk, Decimal("4000"), date(2025, 6, 20), today=date(2025, 6, 20))
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20)), 1)
        self.assertIn("6,000", Notification.objects.get().message)
        pay.confirm_payment(self.user, self.occ.pk, Decimal("6000"), date(2025, 6, 21), today=date(2025, 6, 21))
        self.assertEqual(process_user(self.user, now=at(2025, 6, 21)), 0)

    def test_snooze_hides_reminders_then_they_reappear_without_moving_the_due_date(self):
        self.occ.snoozed_until = at(2025, 6, 20, 12)
        self.occ.save()
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 10)), 0)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 13)), 1)
        self.occ.refresh_from_db()
        self.assertEqual(self.occ.due_date, date(2025, 6, 20))

    def test_per_payment_rules_override_defaults(self):
        ReminderSetting.objects.create(user=self.user, commitment=self.rent, days_before=[2], remind_on_due_day=False)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 13)), 0)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 18)), 1)
        self.assertEqual(Notification.objects.get().offset_days, -2)

    def test_email_channel(self):
        ReminderSetting.objects.create(user=self.user, email=True)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20)), 2)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["a@example.com"])
        self.assertEqual(Notification.objects.get(channel="EMAIL").delivery_status, "SENT")
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 11)), 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_simulated_sms_channel(self):
        Profile.objects.filter(user=self.user).update(mobile="+919876543210")
        ReminderSetting.objects.create(user=self.user, sms=True, in_app=False)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "sms.txt"
            with self.settings(SMS_LOG_FILE=log), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(process_user(self.user, now=at(2025, 6, 20)), 1)
            self.assertIn("+919876543210", log.read_text(encoding="utf-8"))
        self.assertEqual(Notification.objects.get().channel, "SMS_SIM")

    def test_other_users_get_their_own_reminders_only(self):
        other = make_user("b@example.com")
        make_commitment(other, today=date(2025, 6, 1), title="Secret", start_date=date(2025, 6, 20), due_day=20)
        process_user(self.user, now=at(2025, 6, 20))
        self.assertEqual(Notification.objects.filter(user=other).count(), 0)
        process_user(other, now=at(2025, 6, 20))
        self.assertEqual(Notification.objects.filter(user=other).count(), 1)
        self.assertEqual(self.count(), 1)


class ConstraintTests(TestCase):
    def setUp(self):
        self.user, self.other = make_user("a@example.com"), make_user("b@example.com")
        self.commitment = make_commitment(self.user)

    def test_one_default_rule_set_per_user(self):
        ReminderSetting.objects.create(user=self.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ReminderSetting.objects.create(user=self.user)

    def test_one_rule_set_per_payment(self):
        ReminderSetting.objects.create(user=self.user, commitment=self.commitment)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ReminderSetting.objects.create(user=self.user, commitment=self.commitment)

    def test_ownership_checks(self):
        with self.assertRaises(ValidationError):
            ReminderSetting.objects.create(user=self.other, commitment=self.commitment)
        occ = self.commitment.occurrences.first()
        with self.assertRaises(ValidationError):
            Notification.objects.create(user=self.other, occurrence=occ, channel="IN_APP", offset_days=0, title="x", message="y")

    def test_duplicate_slot_rejected_by_database(self):
        occ = self.commitment.occurrences.first()
        Notification.objects.create(user=self.user, occurrence=occ, channel="IN_APP", offset_days=0, title="x", message="y")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Notification.objects.create(user=self.user, occurrence=occ, channel="IN_APP", offset_days=0, title="x", message="y")


class CommandTests(TestCase):
    def test_command_creates_reminders_once_and_logs_the_run(self):
        user = make_user("a@example.com")
        today = timezone.localdate()
        make_commitment(user, today=today, title="Bill", start_date=today, due_day=today.day)
        call_command("process_reminders", stdout=io.StringIO())
        self.assertEqual(Notification.objects.filter(user=user).count(), 1)
        call_command("process_reminders", stdout=io.StringIO())
        self.assertEqual(Notification.objects.filter(user=user).count(), 1)
        run = ReminderRun.objects.filter(source="COMMAND").first()
        self.assertIsNotNone(run)


class ReminderViewTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user, self.other = make_user("a@example.com"), make_user("b@example.com")
        self.client.force_login(self.user)
        self.bill = make_commitment(self.user, today=self.today, title="Electricity", category="UTILITY",
                                    amount=Decimal("1200"), start_date=self.today, due_day=self.today.day)
        self.occ = self.bill.occurrences.get(due_date=self.today)
        process_user(self.user)
        theirs = make_commitment(self.other, today=self.today, title="Secret", start_date=self.today, due_day=self.today.day)
        process_user(self.other)
        self.theirs = theirs

    def test_list_and_bell_show_only_own_notifications(self):
        response = self.client.get(reverse("reminders:notifications"))
        self.assertContains(response, "Electricity is due today")
        self.assertNotContains(response, "Secret")
        self.assertEqual(self.client.get(reverse("reports:dashboard")).context["pf_unread"], 1)

    def test_open_marks_read(self):
        note = Notification.objects.get(user=self.user)
        response = self.client.post(reverse("reminders:notification_open", args=[note.pk]))
        self.assertRedirects(response, reverse("payments:occurrence_detail", args=[self.occ.pk]))
        note.refresh_from_db()
        self.assertIsNotNone(note.read_at)

    def test_other_users_notification_is_404(self):
        note = Notification.objects.get(user=self.other)
        self.assertEqual(self.client.post(reverse("reminders:notification_open", args=[note.pk])).status_code, 404)

    def test_mark_all_read(self):
        self.client.post(reverse("reminders:notifications_read_all"))
        self.assertFalse(Notification.objects.filter(user=self.user, read_at__isnull=True).exists())
        self.assertTrue(Notification.objects.filter(user=self.other, read_at__isnull=True).exists())

    def test_popup_snooze_keeps_due_date(self):
        response = self.client.post(reverse("reminders:snooze", args=[self.occ.pk]), {"when": "1h", "next": "/"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.occ.refresh_from_db()
        self.assertGreater(self.occ.snoozed_until, timezone.now())
        self.assertEqual(self.occ.due_date, self.today)

    def test_snooze_rejects_other_users_and_external_redirects(self):
        other_occ = self.theirs.occurrences.get(due_date=self.today)
        self.assertEqual(self.client.post(reverse("reminders:snooze", args=[other_occ.pk]), {"when": "1h"}).status_code, 404)
        response = self.client.post(reverse("reminders:snooze", args=[self.occ.pk]), {"when": "1h", "next": "https://evil.example/"})
        self.assertEqual(response["Location"], reverse("reports:dashboard"))

    def test_settings_page_and_profile_update(self):
        self.assertEqual(self.client.get(reverse("reminders:settings")).status_code, 200)
        response = self.client.post(reverse("reminders:settings_profile"), {"full_name": "New Name", "language": "te"})
        self.assertRedirects(response, reverse("reminders:settings"), fetch_redirect_response=False)
        self.assertEqual(response.cookies["django_language"].value, "te")
        self.user.refresh_from_db()
        self.assertEqual((self.user.first_name, self.user.profile.language), ("New Name", "te"))

    def test_default_rules_validation_and_saving(self):
        url = reverse("reminders:settings_reminders")
        base = {"remind_on_due_day": "on", "overdue_first_day": "1", "overdue_repeat_days": "3", "in_app": "on"}
        self.assertEqual(self.client.post(url, {**base, "days_before": "x"}).status_code, 200)
        self.assertEqual(self.client.post(url, {**base, "days_before": "40"}).status_code, 200)
        self.assertFalse(ReminderSetting.objects.filter(user=self.user).exists())
        self.client.post(url, {**base, "days_before": "2, 5, 5"})
        self.assertEqual(ReminderSetting.objects.get(user=self.user).days_before, [5, 2])

    def test_email_channel_needs_an_email_address(self):
        Profile.objects.filter(user=self.user).update(email_normalized=None, mobile="+919876543211")
        self.user.email = ""
        self.user.save()
        response = self.client.post(reverse("reminders:settings_reminders"), {
            "days_before": "3", "overdue_first_day": "1", "overdue_repeat_days": "3", "in_app": "on", "email": "on"})
        self.assertContains(response, "Add an email address")
        self.assertFalse(ReminderSetting.objects.filter(user=self.user).exists())

    def test_per_payment_rules_and_isolation(self):
        url = reverse("reminders:commitment_reminders", args=[self.bill.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {"days_before": "2", "overdue_first_day": "2", "overdue_repeat_days": "4", "in_app": "on"})
        self.assertEqual(ReminderSetting.objects.get(commitment=self.bill).overdue_first_day, 2)
        self.client.post(reverse("reminders:commitment_reminders_reset", args=[self.bill.pk]))
        self.assertFalse(ReminderSetting.objects.filter(commitment=self.bill).exists())
        self.assertEqual(self.client.get(reverse("reminders:commitment_reminders", args=[self.theirs.pk])).status_code, 404)

    def test_process_now_button(self):
        response = self.client.post(reverse("reminders:process_now"))
        self.assertRedirects(response, reverse("reminders:settings"))
        self.assertTrue(ReminderRun.objects.filter(user=self.user, source="MANUAL").exists())

    def test_login_required(self):
        self.client.logout()
        for name in ("notifications", "settings"):
            self.assertEqual(self.client.get(reverse(f"reminders:{name}")).status_code, 302)
'''

FILES["reports/tests.py"] = r'''
from datetime import timedelta
from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from payments import services as pay
from payments.testutils import make_commitment, make_user

from . import analytics


class AnalyticsTests(SimpleTestCase):
    def test_nice_axis(self):
        self.assertEqual(analytics.nice_axis(7500), (8000.0, 2000.0))
        self.assertEqual(analytics.nice_axis(0), (4000.0, 1000.0))
        for value in (1, 99, 1000, 4321, 123456, 9999999):
            axis, step = analytics.nice_axis(value)
            self.assertGreaterEqual(axis, value)
            self.assertEqual(axis, step * 4)

    def test_percentages_add_up_to_100(self):
        self.assertEqual(sorted(analytics.allocate_percentages([Decimal(1)] * 3)), [33, 33, 34])
        for values in ([Decimal("10000"), Decimal("2500"), Decimal("1"), Decimal("333.33")], [Decimal(5)]):
            self.assertEqual(sum(analytics.allocate_percentages(values)), 100)
        self.assertEqual(analytics.allocate_percentages([]), [])

    def test_greeting_changes_with_time(self):
        self.assertEqual(
            [str(analytics.greeting(h)) for h in (6, 13, 20)], ["Good morning", "Good afternoon", "Good evening"])


class DashboardTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user, self.other = make_user("a@example.com", "Asha"), make_user("b@example.com")
        self.client.force_login(self.user)
        self.url = reverse("reports:dashboard")

    def bill(self, user=None, **kw):
        data = dict(today=self.today, title="Electricity", category="UTILITY", amount=Decimal("1200"),
                    start_date=self.today, due_day=self.today.day)
        data.update(kw)
        return make_commitment(user or self.user, **data)

    def day(self, response):
        return response.context["data"]["chart"]["days"][0]

    def test_empty_dashboard_renders(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Add payment")
        self.assertContains(response, "Good")
        self.assertEqual(response.context["data"]["chart"]["days"], [])
        self.assertNotContains(response, 'id="pf-popup"')

    def test_totals_chart_data_and_popup(self):
        self.bill()
        response = self.client.get(self.url)
        chart = response.context["data"]["chart"]
        self.assertContains(response, 'id="pf-chart-data"')
        self.assertContains(response, 'id="pf-popup"')
        self.assertGreaterEqual(chart["axisMax"], 1200)
        self.assertEqual(self.day(response)["needs"], 1200.0)
        self.assertEqual(response.context["data"]["tt"]["totals"]["scheduled"], Decimal("1200"))
        self.assertEqual(response.context["attention_count"], 1)

    def test_partial_payment_splits_the_bar(self):
        occ = self.bill().occurrences.get(due_date=self.today)
        pay.confirm_payment(self.user, occ.pk, Decimal("500"), self.today)
        day = self.day(self.client.get(self.url))
        self.assertEqual((day["paid"], day["needs"], day["upcoming"]), (500.0, 700.0, 0.0))

    def test_snoozed_payment_is_not_in_the_popup(self):
        occ = self.bill().occurrences.get(due_date=self.today)
        pay.snooze_occurrence(self.user, occ.pk, timezone.now() + timedelta(hours=2))
        self.assertNotContains(self.client.get(self.url), 'id="pf-popup"')

    def test_unknown_amount_is_counted_but_never_charted(self):
        self.bill(title="Card", category="CREDIT_CARD", amount_type="UNKNOWN", amount=None)
        response = self.client.get(self.url)
        self.assertEqual(self.day(response)["total"], 0.0)
        self.assertEqual(self.day(response)["unknown"], 1)
        self.assertEqual(response.context["data"]["tt"]["totals"]["scheduled"], Decimal("0"))

    def test_category_percentages_and_total(self):
        self.bill()
        self.bill(title="Rent", category="RENT", amount=Decimal("3800"))
        data = self.client.get(self.url).context["data"]
        self.assertEqual(sum(c["percent"] for c in data["categories"]), 100)
        self.assertEqual(data["total"], Decimal("5000"))
        self.assertEqual([c["key"] for c in data["categories"]], ["RENT", "UTILITY"])

    def test_other_users_data_never_appears(self):
        self.bill(user=self.other, title="Secret Rent")
        response = self.client.get(self.url)
        self.assertNotContains(response, "Secret Rent")
        self.assertEqual(response.context["data"]["chart"]["days"], [])

    def test_month_navigation_and_bad_values(self):
        for value in ("", "abc", "2025-13", "2099-01", "1900-01"):
            self.assertEqual(self.client.get(self.url, {"month": value}).status_code, 200)
        self.assertEqual(self.client.get(self.url, {"month": "2025-03"}).context["month_date"].month, 3)

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)


class ReportViewTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user, self.other = make_user("a@example.com"), make_user("b@example.com")
        self.client.force_login(self.user)
        self.url = reverse("reports:reports")
        self.rent = make_commitment(self.user, today=self.today, title="Rent", amount=Decimal("5000"),
                                    start_date=self.today, due_day=self.today.day)
        self.power = make_commitment(self.user, today=self.today, title="Power", category="UTILITY",
                                     amount_type="ESTIMATED", amount=Decimal("1000"),
                                     start_date=self.today, due_day=self.today.day)

    def test_every_tab_renders(self):
        for view in ("summary", "history", "forecast", "loans", "bad"):
            self.assertEqual(self.client.get(self.url, {"view": view}).status_code, 200, view)

    def test_summary_has_datewise_and_category_data(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Date-wise payments")
        self.assertContains(response, "Category breakdown")
        self.assertEqual(response.context["data"]["tt"]["totals"]["scheduled"], Decimal("6000"))

    def test_history_shows_confirmations_and_undone_rows(self):
        occ = self.rent.occurrences.get(due_date=self.today)
        first, _created = pay.confirm_payment(self.user, occ.pk, Decimal("2000"), self.today)
        second, _created = pay.confirm_payment(self.user, occ.pk, Decimal("1000"), self.today)
        pay.reverse_confirmation(self.user, second.pk)
        response = self.client.get(self.url, {"view": "history"})
        self.assertEqual(response.context["total"], Decimal("2000"))
        self.assertContains(response, "Undone")

    def test_forecast_separates_fixed_estimated_and_unknown(self):
        make_commitment(self.user, today=self.today, title="Card", category="CREDIT_CARD", amount_type="UNKNOWN",
                        amount=None, start_date=self.today, due_day=self.today.day)
        rows = analytics.forecast(self.user, self.today, 3)
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertEqual((row["fixed"], row["estimated"], row["unknown"]), (Decimal("5000"), Decimal("1000"), 1))
            self.assertEqual(row["total"], Decimal("6000"))
        self.assertContains(self.client.get(self.url, {"view": "forecast", "months": "3"}), "never added to totals")

    def test_loan_tab_and_isolation(self):
        make_commitment(self.user, today=self.today, category="LOAN_EMI", title="Car loan", amount=Decimal("4000"),
                        start_date=self.today, due_day=self.today.day, installment_count=6)
        make_commitment(self.other, today=self.today, category="LOAN_EMI", title="Secret loan", amount=Decimal("1"),
                        start_date=self.today, due_day=self.today.day, installment_count=2)
        response = self.client.get(self.url, {"view": "loans"})
        self.assertContains(response, "Car loan")
        self.assertNotContains(response, "Secret loan")
        self.assertContains(response, "outstanding loan balance")

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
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

# -------------------------------------------------- settings + urls blocks
if "# >>> PFMS REMINDERS" not in settings_path.read_text():
    block = r'''

# >>> PFMS REMINDERS (managed block) >>>
if "reminders.middleware.LazyReminderMiddleware" not in MIDDLEWARE:
    MIDDLEWARE.append("reminders.middleware.LazyReminderMiddleware")
if "reminders.context.bell" not in TEMPLATES[0]["OPTIONS"]["context_processors"]:
    TEMPLATES[0]["OPTIONS"]["context_processors"].append("reminders.context.bell")
# <<< PFMS REMINDERS <<<
'''
    settings_path.write_text(settings_path.read_text().rstrip("\n") + "\n" + block)
    print("[ok] settings block appended")

if "# >>> PFMS REMINDERS URLS" not in urls_path.read_text():
    block = r'''

# >>> PFMS REMINDERS URLS (managed block) >>>
urlpatterns += [_path("", _include("reminders.urls"))]
# <<< PFMS REMINDERS URLS <<<
'''
    urls_path.write_text(urls_path.read_text().rstrip("\n") + "\n" + block)
    print("[ok] urls block appended")


def run(args, title):
    print(f"\n--- {title} ---")
    result = subprocess.run([sys.executable, "manage.py", *args], capture_output=True, text=True)
    print((result.stdout + result.stderr).strip()[-9000:])
    if result.returncode != 0:
        print(f"\nRESULT: FAILED at '{title}'. Paste this output.")
        sys.exit(1)


run(["check"], "system check")
run(["makemigrations", "reminders"], "create reminders migration")
run(["makemigrations", "--check", "--dry-run"], "confirm no other model changes")
run(["migrate"], "apply migrations")
run(["test", "reminders", "reports", "payments", "loans", "accounts"], "all tests")
print("\nRESULT: PASSED (checks, migration and all tests succeeded)")
