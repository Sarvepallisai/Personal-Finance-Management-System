"""All business rules for payments. Views stay thin and call these functions."""
import datetime as dt
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext as _

from core.formatting import format_inr

from . import scheduling
from .models import (
    MAX_AMOUNT, AmountType, Commitment, Frequency, PaymentConfirmation, PaymentOccurrence,
)


def _today(today):
    return today or timezone.localdate()


def _money(value):
    try:
        amount = Decimal(value)
    except Exception:
        raise ValidationError(_("Enter a valid amount."))
    if not amount.is_finite():
        raise ValidationError(_("Enter a valid amount."))
    if amount.as_tuple().exponent < -2:
        raise ValidationError(_("Amounts can have at most 2 decimal places."))
    if amount < 0:
        raise ValidationError(_("The amount cannot be negative."))
    if amount > MAX_AMOUNT:
        raise ValidationError(_("This amount is too large."))
    return amount.quantize(Decimal("0.01"))


# ------------------------------------------------------------- schedule
def _snapshot(commitment):
    return {
        "title_snapshot": commitment.title,
        "category_snapshot": commitment.category,
        "payment_method_snapshot": commitment.payment_method_nickname,
        "debit_time_snapshot": commitment.debit_time,
    }


def _expected_for(commitment):
    return None if commitment.amount_type == AmountType.UNKNOWN else commitment.amount


def _is_open_ended(commitment):
    return commitment.installment_count is None and commitment.frequency != Frequency.ONE_TIME


def desired_schedule(commitment, through):
    if not commitment.is_active:
        return []
    return scheduling.schedule_for(
        commitment.frequency, commitment.start_date, commitment.due_day,
        commitment.installment_count, commitment.end_date, through,
    )


def _earliest_allowed(commitment, today):
    # Open-ended payments do not create years of old "awaiting" rows.
    if _is_open_ended(commitment):
        year, month = scheduling.shift_month(today.year, today.month, -1)
        return dt.date(year, month, 1)
    return None


@transaction.atomic
def sync_occurrences(commitment, today=None, include_past=False, through=None):
    # Makes future, unconfirmed occurrences match the commitment's current schedule.
    # Past or confirmed occurrences are history and are never edited.
    today = _today(today)
    existing = list(commitment.occurrences.all())
    through = through or scheduling.default_horizon(today)
    if _is_open_ended(commitment) and existing:
        through = max(through, max(o.due_date for o in existing))
    desired = {due: seq for seq, due in desired_schedule(commitment, through)}
    touched = set(
        PaymentConfirmation.objects.filter(occurrence__commitment=commitment)
        .values_list("occurrence_id", flat=True).distinct()
    )
    locked_sequences = {
        o.sequence_number for o in existing
        if o.sequence_number and not o.is_cancelled and (o.due_date < today or o.id in touched)
    }
    by_date = {o.due_date: o for o in existing}
    snapshot, expected, now = _snapshot(commitment), _expected_for(commitment), timezone.now()

    for occ in existing:
        if occ.due_date < today or occ.id in touched:
            continue
        if occ.due_date in desired:
            occ.sequence_number = desired[occ.due_date]
            for field, value in snapshot.items():
                setattr(occ, field, value)
            if occ.amount_type != AmountType.ACTUAL:  # a real bill amount is never overwritten
                occ.expected_amount = expected
                occ.amount_type = commitment.amount_type
            occ.is_cancelled = False
            occ.cancelled_at = None
            occ.save()
        elif not occ.is_cancelled:
            occ.is_cancelled = True
            occ.cancelled_at = now
            occ.save()

    earliest = _earliest_allowed(commitment, today)
    new_rows = []
    for due, seq in desired.items():
        if due in by_date or seq in locked_sequences:
            continue
        if due < today and not include_past:
            continue
        if due < today and earliest and due < earliest:
            continue
        new_rows.append(PaymentOccurrence(
            commitment=commitment, user=commitment.user, due_date=due, sequence_number=seq,
            expected_amount=expected, amount_type=commitment.amount_type, **snapshot,
        ))
    PaymentOccurrence.objects.bulk_create(new_rows, ignore_conflicts=True)
    return len(new_rows)


@transaction.atomic
def extend_schedule(commitment, through, today=None):
    # Adds later months for an open-ended commitment. Never touches existing rows.
    today = _today(today)
    if not commitment.is_active or not _is_open_ended(commitment):
        return 0
    last = commitment.occurrences.aggregate(m=Max("due_date"))["m"]
    snapshot, expected = _snapshot(commitment), _expected_for(commitment)
    rows = []
    for seq, due in desired_schedule(commitment, through):
        if (last is not None and due <= last) or (last is None and due < today):
            continue
        rows.append(PaymentOccurrence(
            commitment=commitment, user=commitment.user, due_date=due, sequence_number=seq,
            expected_amount=expected, amount_type=commitment.amount_type, **snapshot,
        ))
    PaymentOccurrence.objects.bulk_create(rows, ignore_conflicts=True)
    return len(rows)


@transaction.atomic
def ensure_occurrences(user, through=None, today=None):
    # Only open-ended commitments ever need extending, and only when their last
    # occurrence is before `through`: one query when everything is up to date.
    today = _today(today)
    through = through or scheduling.default_horizon(today)
    candidates = (
        Commitment.objects.filter(user=user, is_active=True, installment_count__isnull=True)
        .exclude(frequency=Frequency.ONE_TIME)
        .annotate(last_due=Max("occurrences__due_date"))
    )
    for commitment in candidates:
        if commitment.last_due is not None:
            step = scheduling.STEP_MONTHS[commitment.frequency]
            year, month = scheduling.shift_month(commitment.last_due.year, commitment.last_due.month, step)
            if scheduling.clamp_day(year, month, commitment.due_day) > through:
                continue  # the next occurrence is beyond the horizon: nothing to add
        extend_schedule(commitment, through, today)


@transaction.atomic
def save_commitment(form, user, today=None):
    is_new = form.instance.pk is None
    commitment = form.save(commit=False)
    if is_new:
        commitment.user = user
    commitment.save()
    sync_occurrences(commitment, today, include_past=is_new)
    return commitment


@transaction.atomic
def deactivate_commitment(user, commitment_id, today=None):
    commitment = get_object_or_404(Commitment.objects.select_for_update(), pk=commitment_id, user=user)
    commitment.is_active = False
    commitment.save(update_fields=["is_active", "updated_at"])
    sync_occurrences(commitment, today)
    return commitment


@transaction.atomic
def reactivate_commitment(user, commitment_id, today=None):
    # Only valid future occurrences inside the current schedule and tenure come back.
    commitment = get_object_or_404(Commitment.objects.select_for_update(), pk=commitment_id, user=user)
    commitment.is_active = True
    commitment.save(update_fields=["is_active", "updated_at"])
    sync_occurrences(commitment, today)
    return commitment


# --------------------------------------------------------- confirmations
def _apply_bill_amount(occ, bill_amount):
    bill = _money(bill_amount)
    paid = occ.amount_paid()
    if bill < paid:
        raise ValidationError(
            _("The bill cannot be less than the %(paid)s already confirmed."), params={"paid": format_inr(paid)},
        )
    if occ.amount_type == AmountType.ESTIMATED and occ.original_estimate is None:
        occ.original_estimate = occ.expected_amount
    occ.expected_amount = bill
    occ.amount_type = AmountType.ACTUAL
    occ.save(update_fields=["expected_amount", "amount_type", "original_estimate"])


@transaction.atomic
def set_actual_amount(user, occurrence_id, bill_amount):
    occ = get_object_or_404(PaymentOccurrence.objects.select_for_update(), pk=occurrence_id, user=user)
    if occ.is_cancelled:
        raise ValidationError(_("This payment was cancelled."))
    if occ.amount_type == AmountType.FIXED:
        raise ValidationError(_("This payment has a fixed amount."))
    _apply_bill_amount(occ, bill_amount)
    return occ


@transaction.atomic
def confirm_payment(user, occurrence_id, amount, paid_on, note="", token=None, bill_amount=None, today=None):
    # Returns (confirmation, created). A repeated token returns the first result.
    today = _today(today)
    occ = get_object_or_404(PaymentOccurrence.objects.select_for_update(), pk=occurrence_id, user=user)
    if token:
        previous = PaymentConfirmation.objects.filter(submission_token=token).first()
        if previous:
            if previous.user_id != user.id or previous.occurrence_id != occ.id:
                raise ValidationError(_("This form was already used. Please reload the page."))
            return previous, False
    if occ.is_cancelled:
        raise ValidationError(_("This payment was cancelled."))
    amount = _money(amount)
    if amount <= 0:
        raise ValidationError(_("The amount paid must be more than zero."))
    if paid_on > today:
        raise ValidationError(_("The payment date cannot be in the future."))
    if bill_amount is not None and occ.amount_type != AmountType.FIXED:
        _apply_bill_amount(occ, bill_amount)
    elif occ.expected_amount is None:
        raise ValidationError(_("Enter the bill amount before confirming this payment."))
    if occ.expected_amount == 0:
        raise ValidationError(_("Nothing is due for this payment."))
    remaining = occ.expected_amount - occ.amount_paid()
    if amount > remaining:
        raise ValidationError(
            _("This is more than the remaining amount of %(remaining)s."), params={"remaining": format_inr(remaining)},
        )
    try:
        with transaction.atomic():
            confirmation = PaymentConfirmation.objects.create(
                occurrence=occ, user=user, amount=amount, paid_on=paid_on,
                note=(note or "").strip(), submission_token=token,
            )
    except IntegrityError:
        previous = PaymentConfirmation.objects.filter(submission_token=token).first() if token else None
        if previous and previous.user_id == user.id and previous.occurrence_id == occ.id:
            return previous, False
        raise
    return confirmation, True


@transaction.atomic
def reverse_confirmation(user, confirmation_id):
    # Undo: mark reversed. The row stays as history. Safe to repeat.
    confirmation = get_object_or_404(PaymentConfirmation.objects.select_for_update(), pk=confirmation_id, user=user)
    if confirmation.is_reversed:
        return confirmation, False
    confirmation.is_reversed = True
    confirmation.reversed_at = timezone.now()
    confirmation.save(update_fields=["is_reversed", "reversed_at"])
    return confirmation, True


@transaction.atomic
def confirm_earlier_installments(user, commitment_id, today=None):
    # One explicit user action: mark every earlier unpaid installment as paid on its due date.
    today = _today(today)
    commitment = get_object_or_404(Commitment, pk=commitment_id, user=user)
    rows = (
        PaymentOccurrence.objects.filter(
            commitment=commitment, user=user, is_cancelled=False, due_date__lt=today, expected_amount__gt=0,
        ).with_paid().order_by("due_date", "id")
    )
    count = 0
    for occ in rows:
        remaining = occ.expected_amount - occ.paid_total
        if remaining > 0:
            PaymentConfirmation.objects.create(
                occurrence=occ, user=user, amount=remaining, paid_on=occ.due_date,
                note=_("Marked as paid together with earlier installments"),
            )
            count += 1
    return count


# ---------------------------------------------------------------- snooze
SNOOZE_CHOICES = ("1h", "3h", "tomorrow", "3d")


def snooze_until_for(choice, now=None):
    now = now or timezone.now()
    if choice == "1h":
        return now + dt.timedelta(hours=1)
    if choice == "3h":
        return now + dt.timedelta(hours=3)
    days = {"tomorrow": 1, "3d": 3}[choice]
    local_day = timezone.localtime(now).date() + dt.timedelta(days=days)
    return timezone.make_aware(dt.datetime.combine(local_day, dt.time(9, 0)), timezone.get_current_timezone())


@transaction.atomic
def snooze_occurrence(user, occurrence_id, until, now=None):
    # Reminder postponement only. The due date is never changed.
    now = now or timezone.now()
    if timezone.is_naive(until):
        raise ValidationError(_("Invalid time."))
    if until <= now:
        raise ValidationError(_("Choose a time in the future."))
    if until > now + dt.timedelta(days=30):
        raise ValidationError(_("You can postpone reminders by up to 30 days."))
    occ = get_object_or_404(PaymentOccurrence.objects.select_for_update(), pk=occurrence_id, user=user)
    occ.snoozed_until = until
    occ.snooze_count = min(occ.snooze_count + 1, 30000)
    occ.save(update_fields=["snoozed_until", "snooze_count"])
    return occ


def is_snoozed(occ, now=None):
    return occ.snoozed_until is not None and occ.snoozed_until > (now or timezone.now())
