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
SNOOZE_SLOT_BASE = 1000  # slot numbers above this mean "back after a snooze"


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
            if not (wanted and possible):
                continue
            if _deliver(user, occ, channel, slot, title, message, email, mobile):
                created += 1
            elif _snooze_return_due(occ, channel) and _deliver(
                user, occ, channel, SNOOZE_SLOT_BASE + occ.snooze_count, title, message, email, mobile,
            ):
                created += 1
    # Per-user run records only for the button and for automatic runs that did something.
    if source == "MANUAL" or (source == "LOGIN" and created):
        ReminderRun.objects.create(user=user, created_count=created, source=source)
    return created


def _snooze_return_due(occ, channel):
    # A snooze has ended and the person was last reminded before it ended: remind again, once per snooze.
    if not occ.snooze_count or occ.snoozed_until is None:
        return False
    last = Notification.objects.filter(occurrence=occ, channel=channel).order_by("-created_at").first()
    return last is not None and last.created_at < occ.snoozed_until


def process_all(source="COMMAND"):
    total = 0
    for user in get_user_model().objects.filter(is_active=True).iterator():
        try:
            total += process_user(user, source="COMMAND")
        except Exception:
            logger.exception("Reminder processing failed for user %s", user.pk)
    ReminderRun.objects.create(user=None, created_count=total, source=source)
    return total
