"""PFMS Step 3: Payments, Loans, Confirmation. Safe to re-run."""
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path.cwd()
for needed in ["manage.py", "payments", "loans", "accounts/models.py", "core"]:
    if not (ROOT / needed).exists():
        sys.exit(f"Missing '{needed}'. Run from ~/Documents/PFMS after Steps 1 and 2.")
settings_path = ROOT / "config/settings.py"
urls_path = ROOT / "config/urls.py"
if "# >>> PFMS ACCOUNTS" not in settings_path.read_text():
    sys.exit("Step 2 settings block missing. Run Step 2 first.")

backup = ROOT / ".backups" / (time.strftime("%Y%m%d_%H%M%S") + "_step03")
backup.mkdir(parents=True)
for name in ["config/settings.py", "config/urls.py", "db.sqlite3"]:
    if (ROOT / name).exists():
        shutil.copy2(ROOT / name, backup / name.replace("/", "__"))
print(f"[ok] Backup in {backup.relative_to(ROOT)}")

FILES = {}

# ================================================================== core
FILES["core/templatetags/__init__.py"] = ""

FILES["core/formatting.py"] = r'''
from decimal import Decimal, InvalidOperation


def format_inr(value):
    # 1234567.5 -> "₹12,34,567.50"; whole rupees drop the ".00".
    if value is None:
        return "—"
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return "—"
    sign = "-" if amount < 0 else ""
    whole, paise = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return f"{sign}₹{whole}" + ("" if paise == "00" else "." + paise)
'''

FILES["core/templatetags/pf_extras.py"] = r'''
from django import template

from core.formatting import format_inr

register = template.Library()

CATEGORY_ICONS = {
    "LOAN_EMI": "bank",
    "CREDIT_CARD": "credit-card-2-front",
    "RENT": "house-door",
    "UTILITY": "lightning-charge",
    "OTHER": "wallet2",
}


@register.filter
def inr(value):
    return format_inr(value)


@register.filter
def category_icon(code):
    return CATEGORY_ICONS.get(code, "wallet2")
'''

# ============================================================== payments
FILES["payments/scheduling.py"] = r'''
"""Pure date maths for payment schedules. No database access here."""
import calendar
from datetime import date

STEP_MONTHS = {"MONTHLY": 1, "QUARTERLY": 3, "YEARLY": 12}
MAX_OCCURRENCES = 600


def clamp_day(year, month, day):
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def shift_month(year, month, offset):
    index = year * 12 + (month - 1) + offset
    return index // 12, index % 12 + 1


def first_due_date(start_date, due_day):
    # First date on or after start_date that matches due_day (clamped to month end).
    candidate = clamp_day(start_date.year, start_date.month, due_day)
    if candidate >= start_date:
        return candidate
    year, month = shift_month(start_date.year, start_date.month, 1)
    return clamp_day(year, month, due_day)


def iter_schedule(frequency, start_date, due_day=None, installment_count=None, end_date=None):
    # Yields (sequence, date). Every date is computed from due_day plus the month
    # index, never from the previous date, so 31 -> 28 -> 31 does not drift.
    if frequency == "ONE_TIME":
        if end_date is None or start_date <= end_date:
            yield 1, start_date
        return
    step = STEP_MONTHS[frequency]
    first = first_due_date(start_date, due_day)
    sequence = 1
    while True:
        if installment_count is not None and sequence > installment_count:
            return
        year, month = shift_month(first.year, first.month, (sequence - 1) * step)
        due = clamp_day(year, month, due_day)
        if end_date is not None and due > end_date:
            return
        yield sequence, due
        sequence += 1


def schedule_for(frequency, start_date, due_day, installment_count, end_date, through):
    # Limited series (loans) and one-time payments ignore `through`;
    # open-ended payments are generated up to `through`.
    bounded = installment_count is None and frequency != "ONE_TIME"
    result = []
    for sequence, due in iter_schedule(frequency, start_date, due_day, installment_count, end_date):
        if bounded and due > through:
            break
        result.append((sequence, due))
        if len(result) >= MAX_OCCURRENCES:
            break
    return result


def default_horizon(today, months=12):
    year, month = shift_month(today.year, today.month, months)
    return date(year, month, calendar.monthrange(year, month)[1])
'''

FILES["payments/models.py"] = r'''
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

ZERO = Decimal("0.00")
MAX_AMOUNT = Decimal("9999999999.99")
_MONEY14 = DecimalField(max_digits=14, decimal_places=2)


class Category(models.TextChoices):
    LOAN_EMI = "LOAN_EMI", _("Loan / EMI")
    CREDIT_CARD = "CREDIT_CARD", _("Credit card bill")
    RENT = "RENT", _("Rent")
    UTILITY = "UTILITY", _("Utility bill")
    OTHER = "OTHER", _("Other commitment")


class Frequency(models.TextChoices):
    ONE_TIME = "ONE_TIME", _("One-time")
    MONTHLY = "MONTHLY", _("Every month")
    QUARTERLY = "QUARTERLY", _("Every 3 months")
    YEARLY = "YEARLY", _("Every year")


class AmountType(models.TextChoices):
    FIXED = "FIXED", _("Fixed amount")
    ESTIMATED = "ESTIMATED", _("Estimated amount")
    UNKNOWN = "UNKNOWN", _("Amount not known yet")
    ACTUAL = "ACTUAL", _("Actual bill amount")


COMMITMENT_AMOUNT_TYPES = [c for c in AmountType.choices if c[0] != AmountType.ACTUAL]


class Commitment(models.Model):
    # The recurring template. Individual dated payments are PaymentOccurrence rows.
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="commitments")
    title = models.CharField(max_length=100)
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.OTHER)
    frequency = models.CharField(max_length=15, choices=Frequency.choices, default=Frequency.MONTHLY)
    amount_type = models.CharField(max_length=10, choices=COMMITMENT_AMOUNT_TYPES, default=AmountType.FIXED)
    amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(ZERO)],
    )
    start_date = models.DateField()
    due_day = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(31)],
    )
    installment_count = models.PositiveIntegerField(
        null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(600)],
    )
    end_date = models.DateField(null=True, blank=True)
    payment_method_nickname = models.CharField(max_length=60, blank=True)
    debit_time = models.TimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title", "id"]
        indexes = [models.Index(fields=["user", "is_active"], name="commit_user_active_idx")]
        constraints = [
            models.CheckConstraint(
                condition=Q(amount_type="UNKNOWN", amount__isnull=True)
                | (~Q(amount_type="UNKNOWN") & Q(amount__isnull=False)),
                name="commitment_amount_matches_type",
            ),
            models.CheckConstraint(
                condition=Q(amount__isnull=True) | Q(amount__gte=0), name="commitment_amount_not_negative",
            ),
            models.CheckConstraint(
                condition=Q(amount_type__in=["FIXED", "ESTIMATED", "UNKNOWN"]), name="commitment_amount_type_valid",
            ),
            models.CheckConstraint(
                condition=Q(frequency="ONE_TIME", due_day__isnull=True)
                | (~Q(frequency="ONE_TIME") & Q(due_day__gte=1, due_day__lte=31)),
                name="commitment_due_day_matches_frequency",
            ),
            models.CheckConstraint(
                condition=Q(installment_count__isnull=True) | Q(installment_count__gte=1),
                name="commitment_installments_positive",
            ),
            models.CheckConstraint(
                condition=~Q(category="LOAN_EMI")
                | (Q(frequency="MONTHLY", installment_count__isnull=False) & ~Q(amount_type="UNKNOWN")),
                name="commitment_loan_rules",
            ),
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")), name="commitment_end_after_start",
            ),
        ]

    def __str__(self):
        return self.title

    @property
    def is_loan(self):
        return self.category == Category.LOAN_EMI

    def clean(self):
        errors = {}
        if self.title:
            self.title = " ".join(self.title.split())
        is_loan = self.category == Category.LOAN_EMI
        if self.start_date:
            if self.start_date < timezone.datetime(2000, 1, 1).date():
                errors["start_date"] = _("Enter a date from the year 2000 onward.")
            elif self.start_date.year > timezone.localdate().year + 10:
                errors["start_date"] = _("This date is too far in the future.")
        if is_loan and self.frequency != Frequency.MONTHLY:
            errors["frequency"] = _("Loan installments are monthly.")
        if self.frequency == Frequency.ONE_TIME and not is_loan:
            self.due_day = None
            self.installment_count = None
            self.end_date = None
        elif self.due_day is None and self.start_date:
            self.due_day = self.start_date.day
        if self.amount_type == AmountType.UNKNOWN:
            self.amount = None
        elif self.amount is None:
            errors["amount"] = _("Enter the amount. Use 0 only if nothing is due.")
        if is_loan:
            if self.amount_type == AmountType.UNKNOWN:
                errors["amount_type"] = _("A loan installment needs a fixed or estimated amount.")
            if self.amount is not None and self.amount <= 0:
                errors["amount"] = _("The installment amount must be more than zero.")
            if not self.installment_count:
                errors["installment_count"] = _("Enter the total number of installments.")
        if self.end_date and self.start_date and self.end_date < self.start_date:
            errors["end_date"] = _("The end date cannot be before the start date.")
        if errors:
            raise ValidationError(errors)


class OccurrenceQuerySet(models.QuerySet):
    def for_user(self, user):
        return self.filter(user=user)

    def active(self):
        return self.filter(is_cancelled=False)

    def with_paid(self):
        # Paid amounts come ONLY from non-reversed confirmations.
        return self.annotate(
            paid_total=Coalesce(
                Sum("confirmations__amount", filter=Q(confirmations__is_reversed=False)),
                Value(ZERO, output_field=_MONEY14),
                output_field=_MONEY14,
            )
        )


class PaymentOccurrence(models.Model):
    commitment = models.ForeignKey(Commitment, on_delete=models.PROTECT, related_name="occurrences")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payment_occurrences")
    due_date = models.DateField()  # never changed by reminders or snoozing
    sequence_number = models.PositiveIntegerField(null=True, blank=True)
    expected_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    amount_type = models.CharField(max_length=10, choices=AmountType.choices)
    original_estimate = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    # Snapshots: history stays correct even if the commitment is edited later.
    title_snapshot = models.CharField(max_length=100)
    category_snapshot = models.CharField(max_length=20, choices=Category.choices)
    payment_method_snapshot = models.CharField(max_length=60, blank=True)
    debit_time_snapshot = models.TimeField(null=True, blank=True)
    snoozed_until = models.DateTimeField(null=True, blank=True)  # affects reminders only
    is_cancelled = models.BooleanField(default=False)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = OccurrenceQuerySet.as_manager()

    class Meta:
        ordering = ["due_date", "id"]
        indexes = [
            models.Index(fields=["user", "due_date"], name="occ_user_due_idx"),
            models.Index(fields=["user", "is_cancelled", "due_date"], name="occ_user_canc_due_idx"),
        ]
        constraints = [
            models.UniqueConstraint(fields=["commitment", "due_date"], name="occurrence_unique_per_date"),
            models.CheckConstraint(
                condition=Q(amount_type="UNKNOWN", expected_amount__isnull=True)
                | (~Q(amount_type="UNKNOWN") & Q(expected_amount__isnull=False)),
                name="occurrence_amount_matches_type",
            ),
            models.CheckConstraint(
                condition=Q(expected_amount__isnull=True) | Q(expected_amount__gte=0),
                name="occurrence_expected_not_negative",
            ),
            models.CheckConstraint(
                condition=Q(original_estimate__isnull=True) | Q(original_estimate__gte=0),
                name="occurrence_estimate_not_negative",
            ),
        ]

    def __str__(self):
        return f"{self.title_snapshot} on {self.due_date}"

    def save(self, *args, **kwargs):
        if self.commitment.user_id != self.user_id:
            raise ValidationError(_("A payment must belong to the same user as its commitment."))
        super().save(*args, **kwargs)

    def amount_paid(self):
        # Uses the with_paid() annotation when present, otherwise asks the database.
        if "paid_total" in self.__dict__:
            return self.__dict__["paid_total"]
        total = self.confirmations.filter(is_reversed=False).aggregate(
            t=Coalesce(Sum("amount"), Value(ZERO, output_field=_MONEY14), output_field=_MONEY14)
        )["t"]
        return total


class PaymentConfirmation(models.Model):
    # Source of truth for paid amounts. Undo sets is_reversed; rows are never deleted.
    occurrence = models.ForeignKey(PaymentOccurrence, on_delete=models.PROTECT, related_name="confirmations")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payment_confirmations")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    paid_on = models.DateField()
    note = models.CharField(max_length=200, blank=True)
    submission_token = models.UUIDField(null=True, blank=True, unique=True)
    is_reversed = models.BooleanField(default=False)
    reversed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["occurrence", "is_reversed"], name="conf_occ_rev_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="confirmation_amount_positive"),
        ]

    def __str__(self):
        return f"{self.amount} on {self.paid_on}"

    def save(self, *args, **kwargs):
        if self.occurrence.user_id != self.user_id:
            raise ValidationError(_("A confirmation must belong to the same user as its payment."))
        super().save(*args, **kwargs)
'''

FILES["payments/admin.py"] = r'''
from django.contrib import admin

from .models import Commitment, PaymentConfirmation, PaymentOccurrence


@admin.register(Commitment)
class CommitmentAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "category", "frequency", "amount_type", "amount", "is_active")
    list_filter = ("category", "frequency", "is_active")
    search_fields = ("title",)


class ReadOnlyHistoryAdmin(admin.ModelAdmin):
    def has_delete_permission(self, request, obj=None):
        return False  # financial history is never deleted


@admin.register(PaymentOccurrence)
class PaymentOccurrenceAdmin(ReadOnlyHistoryAdmin):
    list_display = ("title_snapshot", "user", "due_date", "expected_amount", "amount_type", "is_cancelled")
    list_filter = ("is_cancelled", "amount_type")


@admin.register(PaymentConfirmation)
class PaymentConfirmationAdmin(ReadOnlyHistoryAdmin):
    list_display = ("occurrence", "user", "amount", "paid_on", "is_reversed")
    list_filter = ("is_reversed",)
'''

FILES["payments/status.py"] = r'''
from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _

from .models import ZERO


@dataclass(frozen=True)
class StatusInfo:
    key: str
    label: object
    icon: str
    tone: str
    needs_attention: bool


STATUS = {
    "upcoming": StatusInfo("upcoming", _("Upcoming"), "clock", "amber", False),
    "due_today": StatusInfo("due_today", _("Due today"), "calendar-event", "amber", True),
    "awaiting": StatusInfo("awaiting", _("Awaiting confirmation"), "hourglass-split", "red", True),
    "partial": StatusInfo("partial", _("Partially paid"), "pie-chart-fill", "amber", False),
    "partial_overdue": StatusInfo("partial", _("Partially paid"), "pie-chart-fill", "red", True),
    "paid": StatusInfo("paid", _("Paid"), "check-circle-fill", "green", False),
    "no_payment_due": StatusInfo("no_payment_due", _("No payment due"), "dash-circle", "grey", False),
    "cancelled": StatusInfo("cancelled", _("Cancelled"), "x-circle", "grey", False),
}


def settlement(expected, paid):
    # UNPAID, PARTIAL, PAID, or NONE (a zero-value bill: nothing to pay).
    if expected is None:
        return "UNPAID"  # unknown amount: cannot be settled until the bill amount is known
    if expected == 0:
        return "NONE"
    if paid >= expected:
        return "PAID"
    if paid > 0:
        return "PARTIAL"
    return "UNPAID"


def status_for(occ, today):
    if occ.is_cancelled:
        return STATUS["cancelled"]
    code = settlement(occ.expected_amount, occ.amount_paid())
    if code == "NONE":
        return STATUS["no_payment_due"]
    if code == "PAID":
        return STATUS["paid"]
    if code == "PARTIAL":
        return STATUS["partial_overdue" if occ.due_date <= today else "partial"]
    if occ.due_date > today:
        return STATUS["upcoming"]
    if occ.due_date == today:
        return STATUS["due_today"]
    return STATUS["awaiting"]


def decorate(occurrences, today):
    # Adds paid_amount, remaining, settlement_code and status to each occurrence.
    for occ in occurrences:
        paid = occ.amount_paid()
        occ.paid_amount = paid
        occ.remaining = None if occ.expected_amount is None else max(occ.expected_amount - paid, ZERO)
        occ.settlement_code = settlement(occ.expected_amount, paid)
        occ.status = status_for(occ, today)
    return occurrences


def needs_confirmation(occ):
    return occ.status.needs_attention
'''

FILES["payments/services.py"] = r'''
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
    today = _today(today)
    through = through or scheduling.default_horizon(today)
    for commitment in Commitment.objects.filter(user=user, is_active=True):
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
    occ = get_object_or_404(PaymentOccurrence, pk=occurrence_id, user=user)
    occ.snoozed_until = until
    occ.save(update_fields=["snoozed_until"])
    return occ


def is_snoozed(occ, now=None):
    return occ.snoozed_until is not None and occ.snoozed_until > (now or timezone.now())
'''

FILES["payments/timetable.py"] = r'''
import calendar
from datetime import date

from django.utils import timezone

from .models import ZERO, PaymentOccurrence
from .status import decorate, needs_confirmation


def parse_month(value, today):
    try:
        year, month = (int(part) for part in (value or "").split("-"))
        date(year, month, 1)
        if 2000 <= year <= today.year + 5:
            return year, month
    except (ValueError, TypeError):
        pass
    return today.year, today.month


def build_timetable(user, year, month, today=None):
    today = today or timezone.localdate()
    first = date(year, month, 1)
    last = date(year, month, calendar.monthrange(year, month)[1])
    base = PaymentOccurrence.objects.for_user(user).filter(is_cancelled=False)

    occurrences = list(
        base.filter(due_date__range=(first, last)).with_paid().select_related("commitment").order_by("due_date", "id")
    )
    decorate(occurrences, today)

    groups = []
    for occ in occurrences:
        if not groups or groups[-1]["date"] != occ.due_date:
            groups.append({"date": occ.due_date, "items": [], "scheduled": ZERO, "paid": ZERO,
                           "remaining": ZERO, "unknown_count": 0})
        group = groups[-1]
        group["items"].append(occ)
        if occ.expected_amount is None:
            group["unknown_count"] += 1
        else:
            group["scheduled"] += occ.expected_amount
            group["paid"] += occ.paid_amount
            group["remaining"] += occ.remaining
    running = ZERO
    for group in groups:
        running += group["scheduled"]
        group["cumulative"] = running

    totals = {
        "scheduled": sum((g["scheduled"] for g in groups), ZERO),
        "paid": sum((g["paid"] for g in groups), ZERO),
        "remaining": sum((g["remaining"] for g in groups), ZERO),
        "estimated": sum((o.expected_amount for o in occurrences if o.amount_type == "ESTIMATED"), ZERO),
        "unknown_count": sum(g["unknown_count"] for g in groups),
        "attention_count": sum(1 for o in occurrences if needs_confirmation(o)),
    }

    earlier = list(
        base.filter(due_date__lt=first).with_paid().select_related("commitment").order_by("due_date", "id")
    )
    decorate(earlier, today)
    pending = [o for o in earlier if needs_confirmation(o)]
    previous = {
        "items": pending,
        "remaining_total": sum((o.remaining for o in pending if o.remaining is not None), ZERO),
        "unknown_count": sum(1 for o in pending if o.expected_amount is None),
    }
    return {"year": year, "month": month, "first": first, "last": last,
            "groups": groups, "totals": totals, "previous": previous}
'''

FILES["payments/loan_stats.py"] = r'''
from django.utils import timezone

from .models import ZERO
from .status import decorate, needs_confirmation


def loan_summary(commitment, today=None):
    # Scheduled-installment figures only. Outstanding principal is never calculated.
    today = today or timezone.localdate()
    occurrences = list(commitment.occurrences.filter(is_cancelled=False).with_paid().order_by("due_date", "id"))
    decorate(occurrences, today)
    total = commitment.installment_count or len(occurrences)
    done = ("PAID", "NONE")
    completed = sum(1 for o in occurrences if o.settlement_code in done)
    open_items = [o for o in occurrences if o.settlement_code not in done]
    earlier = [
        o for o in open_items
        if o.due_date < today and o.expected_amount and o.settlement_code in ("UNPAID", "PARTIAL")
    ]
    return {
        "occurrences": occurrences,
        "total": total,
        "completed_count": completed,
        "remaining_count": max(total - completed, 0),
        "progress_percent": int(completed * 100 / total) if total else 0,
        "paid_amount": sum((o.paid_amount for o in occurrences), ZERO),
        "remaining_amount": sum((o.remaining for o in open_items if o.remaining is not None), ZERO),
        "attention_count": sum(1 for o in occurrences if needs_confirmation(o)),
        "earlier_count": len(earlier),
        "next_due": next((o for o in open_items), None),
        "finished": total > 0 and completed >= total,
    }
'''

FILES["payments/forms.py"] = r'''
import re
from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from .models import Commitment


class PFFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.HiddenInput):
                continue
            base = "form-select pf-input" if isinstance(widget, forms.Select) else "form-control pf-input"
            widget.attrs["class"] = (widget.attrs.get("class", "") + " " + base).strip()

    def full_clean(self):
        super().full_clean()
        for name in self.errors:
            if name in self.fields:
                widget = self.fields[name].widget
                widget.attrs["class"] = (widget.attrs.get("class", "") + " is-invalid").strip()


DATE_WIDGET = forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})


class CommitmentForm(PFFormMixin, forms.ModelForm):
    class Meta:
        model = Commitment
        fields = [
            "title", "category", "frequency", "amount_type", "amount", "start_date", "due_day",
            "installment_count", "end_date", "payment_method_nickname", "debit_time", "notes",
        ]
        labels = {
            "title": _("Name"),
            "category": _("Type"),
            "frequency": _("How often"),
            "amount_type": _("Amount type"),
            "amount": _("Amount (₹)"),
            "start_date": _("First payment date"),
            "due_day": _("Due day of the month"),
            "installment_count": _("Number of payments"),
            "end_date": _("Last payment date"),
            "payment_method_nickname": _("Payment method nickname"),
            "debit_time": _("Debit time"),
            "notes": _("Notes"),
        }
        help_texts = {
            "title": _("For example: Home loan EMI, HDFC card bill, House rent."),
            "amount": _("Enter 0 only if nothing is due."),
            "due_day": _("Leave blank to use the day of the first payment date."),
            "installment_count": _("Required for loans. For other payments, leave blank if it continues."),
            "payment_method_nickname": _("A nickname only, like “Salary account”. Never type card numbers, PINs or OTPs."),
            "debit_time": _("Optional. The time you expect the money to leave."),
        }
        widgets = {
            "start_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "end_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "debit_time": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            "amount": forms.NumberInput(attrs={"step": "0.01", "min": "0", "inputmode": "decimal"}),
            "due_day": forms.NumberInput(attrs={"min": "1", "max": "31"}),
            "installment_count": forms.NumberInput(attrs={"min": "1", "max": "600"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def clean_payment_method_nickname(self):
        value = " ".join((self.cleaned_data.get("payment_method_nickname") or "").split())
        if re.search(r"\d{9,}", re.sub(r"[\s\-]", "", value)):
            raise forms.ValidationError(
                _("Please do not enter card, account or phone numbers. A nickname like “HDFC card” is enough.")
            )
        return value


class ConfirmPaymentForm(PFFormMixin, forms.Form):
    amount = forms.DecimalField(
        label=_("Amount you paid (₹)"), max_digits=12, decimal_places=2, min_value=Decimal("0.01"),
        widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"}),
    )
    paid_on = forms.DateField(label=_("Date paid"), widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    bill_amount = forms.DecimalField(
        label=_("Actual bill amount (₹)"), required=False, max_digits=12, decimal_places=2,
        min_value=Decimal("0.00"), help_text=_("Enter the real amount on your bill."),
        widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"}),
    )
    note = forms.CharField(label=_("Note"), required=False, max_length=200)
    submission_token = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, occurrence, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.occurrence = occurrence
        if occurrence.amount_type == "FIXED":
            del self.fields["bill_amount"]
        else:
            self.fields["bill_amount"].required = occurrence.expected_amount is None

    def clean(self):
        cleaned = super().clean()
        if self.errors.get("submission_token"):
            self.add_error(None, _("Please reload the page and try again."))
        return cleaned


class BillAmountForm(PFFormMixin, forms.Form):
    amount = forms.DecimalField(
        label=_("Bill amount (₹)"), max_digits=12, decimal_places=2, min_value=Decimal("0.00"),
        widget=forms.NumberInput(attrs={"step": "0.01", "inputmode": "decimal"}),
    )


class SnoozeForm(PFFormMixin, forms.Form):
    when = forms.ChoiceField(
        label=_("Remind me again"),
        choices=[("1h", _("In 1 hour")), ("3h", _("In 3 hours")), ("tomorrow", _("Tomorrow morning")), ("3d", _("In 3 days"))],
    )
'''

FILES["payments/views.py"] = r'''
import uuid
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST

from . import scheduling, services
from .forms import BillAmountForm, CommitmentForm, ConfirmPaymentForm, SnoozeForm
from .models import Category, Commitment, PaymentConfirmation, PaymentOccurrence
from .status import decorate, needs_confirmation
from .timetable import build_timetable, parse_month


def _commitment_redirect(commitment):
    if commitment.is_loan:
        return redirect("loans:loan_detail", pk=commitment.pk)
    return redirect("payments:commitment_detail", pk=commitment.pk)


@login_required
def commitment_list(request):
    today = timezone.localdate()
    services.ensure_occurrences(request.user, today=today)
    category = request.GET.get("category", "")
    queryset = Commitment.objects.filter(user=request.user)
    if category in Category.values:
        queryset = queryset.filter(category=category)
    commitments = list(queryset.order_by("title", "id"))

    wanted = {c.pk for c in commitments if c.is_active}
    next_map = {}
    if wanted:
        upcoming = (
            PaymentOccurrence.objects.for_user(request.user)
            .filter(is_cancelled=False, due_date__gte=today, commitment_id__in=wanted)
            .with_paid().order_by("due_date", "id")
        )
        for occ in upcoming.iterator():
            if occ.commitment_id in next_map:
                continue
            decorate([occ], today)
            if occ.settlement_code in ("PAID", "NONE"):
                continue
            next_map[occ.commitment_id] = occ
            if len(next_map) == len(wanted):
                break
    for commitment in commitments:
        commitment.next_occurrence = next_map.get(commitment.pk)

    due = list(
        PaymentOccurrence.objects.for_user(request.user)
        .filter(is_cancelled=False, due_date__lte=today).with_paid().order_by("due_date", "id")
    )
    decorate(due, today)
    needs = [o for o in due if needs_confirmation(o)]
    return render(request, "payments/commitment_list.html", {
        "active": [c for c in commitments if c.is_active],
        "inactive": [c for c in commitments if not c.is_active],
        "needs": needs[:15],
        "needs_total": len(needs),
        "category": category,
        "categories": Category.choices,
    })


@login_required
@require_http_methods(["GET", "POST"])
def commitment_new(request):
    initial = {}
    chosen = request.GET.get("category")
    if chosen in Category.values:
        initial["category"] = chosen
    form = CommitmentForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        commitment = services.save_commitment(form, request.user)
        messages.success(request, _("Saved. Your payment schedule has been created."))
        return _commitment_redirect(commitment)
    return render(request, "payments/commitment_form.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
def commitment_edit(request, pk):
    commitment = get_object_or_404(Commitment, pk=pk, user=request.user)
    form = CommitmentForm(request.POST or None, instance=commitment)
    if request.method == "POST" and form.is_valid():
        services.save_commitment(form, request.user)
        messages.success(request, _("Changes saved for future payments."))
        return _commitment_redirect(commitment)
    return render(request, "payments/commitment_form.html", {"form": form, "commitment": commitment})


@login_required
def commitment_detail(request, pk):
    commitment = get_object_or_404(Commitment, pk=pk, user=request.user)
    if commitment.is_loan:
        return redirect("loans:loan_detail", pk=commitment.pk)
    today = timezone.localdate()
    services.ensure_occurrences(request.user, today=today)
    occurrences = list(commitment.occurrences.filter(is_cancelled=False).with_paid().order_by("due_date", "id"))
    decorate(occurrences, today)
    needs, upcoming, history = [], [], []
    for occ in occurrences:
        if needs_confirmation(occ):
            needs.append(occ)
        elif occ.settlement_code in ("PAID", "NONE"):
            history.append(occ)
        else:
            upcoming.append(occ)
    history.reverse()
    return render(request, "payments/commitment_detail.html", {
        "c": commitment, "needs": needs, "upcoming": upcoming, "history": history,
    })


@login_required
@require_POST
def commitment_deactivate(request, pk):
    commitment = services.deactivate_commitment(request.user, pk)
    messages.success(request, _("Deactivated. Future unconfirmed payments were cancelled; your history is kept."))
    return _commitment_redirect(commitment)


@login_required
@require_POST
def commitment_reactivate(request, pk):
    commitment = services.reactivate_commitment(request.user, pk)
    messages.success(request, _("Reactivated. Valid future payments are back on your schedule."))
    return _commitment_redirect(commitment)


# ------------------------------------------------------------ occurrences
def _load_occurrence(request, pk):
    return get_object_or_404(
        PaymentOccurrence.objects.for_user(request.user).with_paid().select_related("commitment"), pk=pk,
    )


def _occurrence_page(request, occ, confirm_form=None, bill_form=None):
    today = timezone.localdate()
    decorate([occ], today)
    if confirm_form is None:
        initial = {"paid_on": today, "submission_token": uuid.uuid4()}
        if occ.remaining:
            initial["amount"] = occ.remaining
        if occ.amount_type == "ESTIMATED":
            initial["bill_amount"] = occ.expected_amount
        confirm_form = ConfirmPaymentForm(occ, initial=initial)
    can_pay = not occ.is_cancelled and occ.settlement_code in ("UNPAID", "PARTIAL")
    return render(request, "payments/occurrence_detail.html", {
        "occ": occ,
        "today": today,
        "confirm_form": confirm_form,
        "bill_form": bill_form or BillAmountForm(),
        "snooze_form": SnoozeForm(),
        "confirmations": occ.confirmations.all(),
        "snoozed": services.is_snoozed(occ),
        "can_pay": can_pay,
        "can_edit_bill": not occ.is_cancelled and occ.amount_type != "FIXED",
    })


@login_required
def occurrence_detail(request, pk):
    return _occurrence_page(request, _load_occurrence(request, pk))


@login_required
@require_POST
def occurrence_confirm(request, pk):
    occ = _load_occurrence(request, pk)
    form = ConfirmPaymentForm(occ, request.POST)
    if form.is_valid():
        data = form.cleaned_data
        try:
            _confirmation, created = services.confirm_payment(
                request.user, occ.pk, amount=data["amount"], paid_on=data["paid_on"], note=data["note"],
                token=data["submission_token"], bill_amount=data.get("bill_amount"),
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            if created:
                messages.success(request, _("Payment confirmed."))
            else:
                messages.info(request, _("This payment was already recorded."))
            return redirect("payments:occurrence_detail", pk=occ.pk)
    return _occurrence_page(request, _load_occurrence(request, pk), confirm_form=form)


@login_required
@require_POST
def occurrence_bill(request, pk):
    occ = _load_occurrence(request, pk)
    form = BillAmountForm(request.POST)
    if form.is_valid():
        try:
            services.set_actual_amount(request.user, occ.pk, form.cleaned_data["amount"])
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Bill amount updated."))
            return redirect("payments:occurrence_detail", pk=occ.pk)
    return _occurrence_page(request, _load_occurrence(request, pk), bill_form=form)


@login_required
@require_POST
def occurrence_snooze(request, pk):
    occ = _load_occurrence(request, pk)
    form = SnoozeForm(request.POST)
    if form.is_valid():
        until = services.snooze_until_for(form.cleaned_data["when"])
        try:
            services.snooze_occurrence(request.user, occ.pk, until)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, _("Reminders paused. The due date has not changed."))
    return redirect("payments:occurrence_detail", pk=occ.pk)


@login_required
@require_POST
def confirmation_undo(request, pk):
    confirmation, changed = services.reverse_confirmation(request.user, pk)
    if changed:
        messages.success(request, _("The confirmation was undone. It stays in your history."))
    return redirect("payments:occurrence_detail", pk=confirmation.occurrence_id)


# --------------------------------------------------------------- schedule
@login_required
def schedule(request):
    today = timezone.localdate()
    year, month = parse_month(request.GET.get("month"), today)
    last_day = scheduling.clamp_day(year, month, 31)
    services.ensure_occurrences(request.user, through=last_day, today=today)
    data = build_timetable(request.user, year, month, today)
    prev_year, prev_month = scheduling.shift_month(year, month, -1)
    next_year, next_month = scheduling.shift_month(year, month, 1)
    return render(request, "payments/schedule.html", {
        "tt": data,
        "month_date": date(year, month, 1),
        "prev_month": f"{prev_year:04d}-{prev_month:02d}",
        "next_month": f"{next_year:04d}-{next_month:02d}",
        "is_current": (year, month) == (today.year, today.month),
    })
'''

FILES["payments/urls.py"] = r'''
from django.urls import path

from . import views

app_name = "payments"

urlpatterns = [
    path("", views.commitment_list, name="commitment_list"),
    path("new/", views.commitment_new, name="commitment_new"),
    path("schedule/", views.schedule, name="schedule"),
    path("<int:pk>/", views.commitment_detail, name="commitment_detail"),
    path("<int:pk>/edit/", views.commitment_edit, name="commitment_edit"),
    path("<int:pk>/deactivate/", views.commitment_deactivate, name="commitment_deactivate"),
    path("<int:pk>/reactivate/", views.commitment_reactivate, name="commitment_reactivate"),
    path("occurrence/<int:pk>/", views.occurrence_detail, name="occurrence_detail"),
    path("occurrence/<int:pk>/confirm/", views.occurrence_confirm, name="occurrence_confirm"),
    path("occurrence/<int:pk>/bill/", views.occurrence_bill, name="occurrence_bill"),
    path("occurrence/<int:pk>/snooze/", views.occurrence_snooze, name="occurrence_snooze"),
    path("confirmation/<int:pk>/undo/", views.confirmation_undo, name="confirmation_undo"),
]
'''

# ================================================================== loans
FILES["loans/views.py"] = r'''
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from payments import services
from payments.loan_stats import loan_summary
from payments.models import Category, Commitment


def _loan_or_404(request, pk):
    return get_object_or_404(Commitment, pk=pk, user=request.user, category=Category.LOAN_EMI)


@login_required
def loan_list(request):
    today = timezone.localdate()
    loans = Commitment.objects.filter(user=request.user, category=Category.LOAN_EMI).order_by("-is_active", "title")
    items = [(loan, loan_summary(loan, today)) for loan in loans]
    return render(request, "loans/loan_list.html", {
        "active": [i for i in items if i[0].is_active],
        "inactive": [i for i in items if not i[0].is_active],
    })


@login_required
def loan_detail(request, pk):
    loan = _loan_or_404(request, pk)
    summary = loan_summary(loan, timezone.localdate())
    return render(request, "loans/loan_detail.html", {"loan": loan, "s": summary})


@login_required
@require_POST
def loan_confirm_earlier(request, pk):
    loan = _loan_or_404(request, pk)
    if request.POST.get("agree") != "on":
        messages.error(request, _("Please tick the box to confirm that you paid these installments."))
    else:
        count = services.confirm_earlier_installments(request.user, loan.pk)
        messages.success(request, _("%(count)s earlier installments were marked as paid.") % {"count": count})
    return redirect("loans:loan_detail", pk=loan.pk)
'''

FILES["loans/urls.py"] = r'''
from django.urls import path

from . import views

app_name = "loans"

urlpatterns = [
    path("", views.loan_list, name="loan_list"),
    path("<int:pk>/", views.loan_detail, name="loan_detail"),
    path("<int:pk>/confirm-earlier/", views.loan_confirm_earlier, name="loan_confirm_earlier"),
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
</head>
<body>
{% with section=request.resolver_match.app_name %}
<div class="pf-shell">
  <aside class="pf-sidebar" aria-label="{% trans 'Main navigation' %}">
    <div class="pf-brand">
      <div class="pf-brand-mark" aria-hidden="true"><i class="bi bi-calendar-check"></i></div>
      <div><div class="pf-brand-name">PFMS</div><div class="pf-brand-tag">{% trans "Plan. Remind. Confirm." %}</div></div>
    </div>
    <nav class="pf-nav">
      <a class="pf-nav-link{% if section == 'reports' %} active{% endif %}" href="{% url 'reports:dashboard' %}"><i class="bi bi-house-door"></i><span>{% trans "Home" %}</span></a>
      <a class="pf-nav-link{% if section == 'payments' %} active{% endif %}" href="{% url 'payments:commitment_list' %}"><i class="bi bi-wallet2"></i><span>{% trans "Payments" %}</span></a>
      <a class="pf-nav-link{% if section == 'loans' %} active{% endif %}" href="{% url 'loans:loan_list' %}"><i class="bi bi-bank"></i><span>{% trans "Loans" %}</span></a>
      <span class="pf-nav-link is-disabled" aria-disabled="true" title="{% trans 'Coming soon' %}"><i class="bi bi-bar-chart"></i><span>{% trans "Reports" %}</span></span>
      <span class="pf-nav-link is-disabled" aria-disabled="true" title="{% trans 'Coming soon' %}"><i class="bi bi-gear"></i><span>{% trans "Settings" %}</span></span>
    </nav>
  </aside>

  <div class="pf-main">
    <header class="pf-topbar">
      <div class="pf-top-brand"><span class="pf-brand-mark sm" aria-hidden="true"><i class="bi bi-calendar-check"></i></span><strong>PFMS</strong></div>
      <div class="pf-top-actions">
        <button type="button" class="pf-icon-btn" disabled aria-label="{% trans 'Notifications (coming soon)' %}" title="{% trans 'Notifications are coming soon' %}"><i class="bi bi-bell"></i></button>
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
    <a class="{% if section == 'reports' %}active{% endif %}" href="{% url 'reports:dashboard' %}"><i class="bi bi-house-door"></i><span>{% trans "Home" %}</span></a>
    <a class="{% if section == 'payments' %}active{% endif %}" href="{% url 'payments:commitment_list' %}"><i class="bi bi-wallet2"></i><span>{% trans "Payments" %}</span></a>
    <a class="{% if section == 'loans' %}active{% endif %}" href="{% url 'loans:loan_list' %}"><i class="bi bi-bank"></i><span>{% trans "Loans" %}</span></a>
    <span class="is-disabled" aria-disabled="true"><i class="bi bi-bar-chart"></i><span>{% trans "Reports" %}</span></span>
    <span class="is-disabled" aria-disabled="true"><i class="bi bi-gear"></i><span>{% trans "Settings" %}</span></span>
  </nav>
</div>
{% endwith %}
<script src="{% static 'js/app.js' %}" defer></script>
</body>
</html>
'''

FILES["templates/reports/dashboard_stub.html"] = r'''
{% extends "base_app.html" %}{% load i18n %}
{% block title %}{% trans "Home" %}{% endblock %}
{% block content %}
<div class="pf-page-head"><h1 class="pf-h1">{% blocktrans with name=user.first_name|default:user.username %}Hello, {{ name }}{% endblocktrans %}</h1></div>
<div class="pf-alert pf-alert-info" role="status"><div>{% trans "Temporary page: the full dashboard with charts is built in a later step." %}</div></div>
<div class="pf-actions">
  <a class="btn pf-btn pf-btn-primary pf-btn-inline" href="{% url 'payments:commitment_new' %}"><i class="bi bi-plus-lg"></i> {% trans "Add payment" %}</a>
  <a class="btn pf-btn pf-btn-secondary pf-btn-inline" href="{% url 'payments:schedule' %}"><i class="bi bi-calendar3"></i> {% trans "Monthly schedule" %}</a>
  <a class="btn pf-btn pf-btn-secondary pf-btn-inline" href="{% url 'payments:commitment_list' %}"><i class="bi bi-wallet2"></i> {% trans "Payments" %}</a>
</div>
{% endblock %}
'''

FILES["templates/payments/_status_badge.html"] = r'''<span class="pf-badge pf-tone-{{ status.tone }}"><i class="bi bi-{{ status.icon }}" aria-hidden="true"></i> {{ status.label }}</span>'''

FILES["templates/payments/_occurrence_row.html"] = r'''
{% load i18n pf_extras %}
<a class="pf-row" href="{% url 'payments:occurrence_detail' o.pk %}">
  <span class="pf-row-icon"><i class="bi bi-{{ o.category_snapshot|category_icon }}" aria-hidden="true"></i></span>
  <span class="pf-row-main">
    <span class="pf-row-title">{{ o.title_snapshot }}{% if show_seq and o.sequence_number %} · #{{ o.sequence_number }}{% endif %}</span>
    <span class="pf-row-sub">{{ o.due_date|date:"j M Y" }} {% include "payments/_status_badge.html" with status=o.status %}</span>
  </span>
  <span class="pf-row-amount">
    {% if o.expected_amount is None %}<span class="pf-amount-unknown">{% trans "Amount to be confirmed" %}</span>
    {% else %}<span class="pf-amount">{{ o.expected_amount|inr }}</span>
      {% if o.paid_amount %}<span class="pf-amount-sub">{% blocktrans with p=o.paid_amount|inr %}{{ p }} paid{% endblocktrans %}</span>{% endif %}
      {% if o.amount_type == "ESTIMATED" %}<span class="pf-tag">{% trans "Estimated" %}</span>{% endif %}
    {% endif %}
  </span>
</a>
'''

FILES["templates/payments/commitment_list.html"] = r'''
{% extends "base_app.html" %}{% load i18n pf_extras %}
{% block title %}{% trans "Payments" %}{% endblock %}
{% block content %}
<div class="pf-page-head">
  <h1 class="pf-h1">{% trans "Payments" %}</h1>
  <div class="pf-actions">
    <a class="btn pf-btn pf-btn-secondary pf-btn-inline" href="{% url 'payments:schedule' %}"><i class="bi bi-calendar3"></i> {% trans "Monthly schedule" %}</a>
    <a class="btn pf-btn pf-btn-primary pf-btn-inline" href="{% url 'payments:commitment_new' %}"><i class="bi bi-plus-lg"></i> {% trans "Add payment" %}</a>
  </div>
</div>

{% if needs %}
<section class="pf-section">
  <h2 class="pf-h2">{% trans "Needs your confirmation" %}</h2>
  <div class="pf-card pf-list">{% for o in needs %}{% include "payments/_occurrence_row.html" with o=o %}{% endfor %}</div>
  {% if needs_total > needs|length %}<p class="pf-muted">{% blocktrans with n=needs_total %}Showing the oldest 15 of {{ n }}. Open the monthly schedule to see the rest.{% endblocktrans %}</p>{% endif %}
</section>
{% endif %}

<nav class="pf-chips" aria-label="{% trans 'Filter by type' %}">
  <a class="pf-chip{% if not category %} active{% endif %}" href="{% url 'payments:commitment_list' %}">{% trans "All" %}</a>
  {% for value, label in categories %}<a class="pf-chip{% if category == value %} active{% endif %}" href="?category={{ value }}">{{ label }}</a>{% endfor %}
</nav>

{% if active %}
<div class="pf-grid">
  {% for c in active %}{% include "payments/_commitment_card.html" %}{% endfor %}
</div>
{% else %}
<div class="pf-card pf-empty">
  <i class="bi bi-wallet2" aria-hidden="true"></i>
  <h2 class="pf-h2">{% trans "No payments yet" %}</h2>
  <p class="pf-muted">{% trans "Add a loan, a credit card bill, rent or any other payment, and PFMS will build your schedule." %}</p>
  <a class="btn pf-btn pf-btn-primary pf-btn-inline" href="{% url 'payments:commitment_new' %}">{% trans "Add your first payment" %}</a>
</div>
{% endif %}

{% if inactive %}
<details class="pf-section">
  <summary class="pf-h2 pf-summary">{% trans "Deactivated payments" %} ({{ inactive|length }})</summary>
  <div class="pf-grid">{% for c in inactive %}{% include "payments/_commitment_card.html" %}{% endfor %}</div>
</details>
{% endif %}
{% endblock %}
'''

FILES["templates/payments/_commitment_card.html"] = r'''
{% load i18n pf_extras %}
<a class="pf-card pf-commit{% if not c.is_active %} is-inactive{% endif %}" href="{% url 'payments:commitment_detail' c.pk %}">
  <div class="pf-commit-head">
    <span class="pf-row-icon"><i class="bi bi-{{ c.category|category_icon }}" aria-hidden="true"></i></span>
    <div><div class="pf-row-title">{{ c.title }}</div><div class="pf-row-sub">{{ c.get_category_display }} · {{ c.get_frequency_display }}</div></div>
  </div>
  <div class="pf-commit-amount">
    {% if c.amount_type == "UNKNOWN" %}<span class="pf-amount-unknown">{% trans "Amount to be confirmed" %}</span>
    {% else %}{{ c.amount|inr }}{% if c.amount_type == "ESTIMATED" %} <span class="pf-tag">{% trans "Estimated" %}</span>{% endif %}{% endif %}
  </div>
  {% if c.next_occurrence %}<div class="pf-row-sub">{% trans "Next:" %} {{ c.next_occurrence.due_date|date:"j M Y" }} {% include "payments/_status_badge.html" with status=c.next_occurrence.status %}</div>{% endif %}
  {% if not c.is_active %}<div class="pf-row-sub"><span class="pf-badge pf-tone-grey">{% trans "Deactivated" %}</span></div>{% endif %}
</a>
'''

FILES["templates/payments/commitment_form.html"] = r'''
{% extends "base_app.html" %}{% load i18n %}
{% block title %}{% if commitment %}{% trans "Edit payment" %}{% else %}{% trans "Add payment" %}{% endif %}{% endblock %}
{% block content %}
<div class="pf-page-head"><h1 class="pf-h1">{% if commitment %}{% trans "Edit payment" %}{% else %}{% trans "Add payment" %}{% endif %}</h1></div>
{% if commitment %}<div class="pf-alert pf-alert-info"><div>{% trans "Changes apply to future, unconfirmed payments only. Past and confirmed payments keep their original details." %}</div></div>{% endif %}
<form method="post" novalidate data-once data-commitment-form class="pf-card pf-form">
  {% csrf_token %}
  {% include "accounts/_form_errors.html" %}
  {% include "accounts/_field.html" with field=form.title %}
  {% include "accounts/_field.html" with field=form.category %}
  <div data-hide-loan>{% include "accounts/_field.html" with field=form.frequency %}</div>
  {% include "accounts/_field.html" with field=form.amount_type %}
  <div data-amount>{% include "accounts/_field.html" with field=form.amount %}</div>
  {% include "accounts/_field.html" with field=form.start_date %}
  <div data-recurring>
    {% include "accounts/_field.html" with field=form.due_day optional=True %}
    {% include "accounts/_field.html" with field=form.installment_count %}
    {% include "accounts/_field.html" with field=form.end_date optional=True %}
  </div>
  {% include "accounts/_field.html" with field=form.payment_method_nickname optional=True %}
  {% include "accounts/_field.html" with field=form.debit_time optional=True %}
  {% include "accounts/_field.html" with field=form.notes optional=True %}
  <div class="pf-actions">
    <button type="submit" class="btn pf-btn pf-btn-primary pf-btn-inline">{% trans "Save" %}</button>
    <a class="btn pf-btn pf-btn-secondary pf-btn-inline" href="{% if commitment %}{% url 'payments:commitment_detail' commitment.pk %}{% else %}{% url 'payments:commitment_list' %}{% endif %}">{% trans "Cancel" %}</a>
  </div>
</form>
{% endblock %}
'''

FILES["templates/payments/commitment_detail.html"] = r'''
{% extends "base_app.html" %}{% load i18n pf_extras %}
{% block title %}{{ c.title }}{% endblock %}
{% block content %}
<a class="pf-back" href="{% url 'payments:commitment_list' %}"><i class="bi bi-arrow-left"></i> {% trans "Payments" %}</a>
<div class="pf-page-head">
  <h1 class="pf-h1">{{ c.title }}{% if not c.is_active %} <span class="pf-badge pf-tone-grey">{% trans "Deactivated" %}</span>{% endif %}</h1>
  <div class="pf-actions">
    <a class="btn pf-btn pf-btn-secondary pf-btn-inline" href="{% url 'payments:commitment_edit' c.pk %}"><i class="bi bi-pencil"></i> {% trans "Edit" %}</a>
    {% if c.is_active %}
    <form method="post" action="{% url 'payments:commitment_deactivate' c.pk %}" data-confirm="{% trans 'Deactivate this payment? Future unconfirmed payments will be cancelled. Your history is kept.' %}">{% csrf_token %}<button class="btn pf-btn pf-btn-secondary pf-btn-inline" type="submit"><i class="bi bi-pause-circle"></i> {% trans "Deactivate" %}</button></form>
    {% else %}
    <form method="post" action="{% url 'payments:commitment_reactivate' c.pk %}">{% csrf_token %}<button class="btn pf-btn pf-btn-primary pf-btn-inline" type="submit"><i class="bi bi-play-circle"></i> {% trans "Reactivate" %}</button></form>
    {% endif %}
  </div>
</div>

<div class="pf-card pf-facts">
  <div><span>{% trans "Type" %}</span><strong>{{ c.get_category_display }}</strong></div>
  <div><span>{% trans "How often" %}</span><strong>{{ c.get_frequency_display }}</strong></div>
  <div><span>{% trans "Amount" %}</span><strong>{% if c.amount_type == "UNKNOWN" %}{% trans "To be confirmed" %}{% else %}{{ c.amount|inr }}{% endif %} · {{ c.get_amount_type_display }}</strong></div>
  <div><span>{% trans "First payment" %}</span><strong>{{ c.start_date|date:"j M Y" }}</strong></div>
  {% if c.due_day %}<div><span>{% trans "Due day" %}</span><strong>{{ c.due_day }}</strong></div>{% endif %}
  {% if c.installment_count %}<div><span>{% trans "Number of payments" %}</span><strong>{{ c.installment_count }}</strong></div>{% endif %}
  {% if c.payment_method_nickname %}<div><span>{% trans "Payment method" %}</span><strong>{{ c.payment_method_nickname }}</strong></div>{% endif %}
  {% if c.debit_time %}<div><span>{% trans "Debit time" %}</span><strong>{{ c.debit_time|time:"g:i A" }}</strong></div>{% endif %}
</div>
{% if c.notes %}<p class="pf-muted">{{ c.notes }}</p>{% endif %}

{% if needs %}<section class="pf-section"><h2 class="pf-h2">{% trans "Needs your confirmation" %}</h2><div class="pf-card pf-list">{% for o in needs %}{% include "payments/_occurrence_row.html" with o=o %}{% endfor %}</div></section>{% endif %}
{% if upcoming %}<section class="pf-section"><h2 class="pf-h2">{% trans "Upcoming" %}</h2><div class="pf-card pf-list">{% for o in upcoming %}{% include "payments/_occurrence_row.html" with o=o %}{% endfor %}</div></section>{% endif %}
{% if history %}<section class="pf-section"><h2 class="pf-h2">{% trans "Paid history" %}</h2><div class="pf-card pf-list">{% for o in history %}{% include "payments/_occurrence_row.html" with o=o %}{% endfor %}</div></section>{% endif %}
{% if not needs and not upcoming and not history %}<div class="pf-card pf-empty"><p class="pf-muted">{% trans "There are no scheduled payments right now." %}</p></div>{% endif %}
{% endblock %}
'''

FILES["templates/payments/occurrence_detail.html"] = r'''
{% extends "base_app.html" %}{% load i18n pf_extras %}
{% block title %}{{ occ.title_snapshot }}{% endblock %}
{% block content %}
<a class="pf-back" href="{% url 'payments:commitment_detail' occ.commitment_id %}"><i class="bi bi-arrow-left"></i> {{ occ.commitment.title }}</a>
<div class="pf-page-head">
  <div>
    <h1 class="pf-h1">{{ occ.title_snapshot }}{% if occ.sequence_number and occ.category_snapshot == "LOAN_EMI" %} · #{{ occ.sequence_number }}{% endif %}</h1>
    <p class="pf-muted pf-mb0">{{ occ.get_category_snapshot_display }} · {% blocktrans with d=occ.due_date|date:"l, j F Y" %}Due {{ d }}{% endblocktrans %}{% if occ.payment_method_snapshot %} · {{ occ.payment_method_snapshot }}{% endif %}{% if occ.debit_time_snapshot %} · {{ occ.debit_time_snapshot|time:"g:i A" }}{% endif %}</p>
  </div>
  {% include "payments/_status_badge.html" with status=occ.status %}
</div>

{% if occ.is_cancelled %}<div class="pf-alert pf-alert-info"><div>{% trans "This payment was cancelled because the schedule changed. Its history is kept." %}</div></div>{% endif %}

<div class="pf-stats">
  <div class="pf-card pf-stat"><span>{% trans "Amount due" %}</span>
    <strong>{% if occ.expected_amount is None %}{% trans "To be confirmed" %}{% else %}{{ occ.expected_amount|inr }}{% endif %}</strong>
    {% if occ.amount_type == "ESTIMATED" %}<em>{% trans "Estimated" %}</em>{% elif occ.amount_type == "ACTUAL" %}<em>{% trans "Actual bill" %}{% if occ.original_estimate is not None %} · {% blocktrans with e=occ.original_estimate|inr %}estimate was {{ e }}{% endblocktrans %}{% endif %}</em>{% endif %}</div>
  <div class="pf-card pf-stat"><span>{% trans "Confirmed paid" %}</span><strong class="pf-green">{{ occ.paid_amount|inr }}</strong></div>
  <div class="pf-card pf-stat"><span>{% trans "Remaining" %}</span><strong>{% if occ.remaining is None %}—{% else %}{{ occ.remaining|inr }}{% endif %}</strong></div>
</div>

{% if occ.expected_amount is None and not occ.is_cancelled %}<div class="pf-alert pf-alert-info"><div>{% trans "The amount for this bill is not known yet. Enter the bill amount below when you receive it." %}</div></div>{% endif %}
{% if occ.settlement_code == "NONE" %}<div class="pf-alert pf-alert-success"><div>{% trans "This bill is ₹0, so nothing needs to be paid." %}</div></div>{% endif %}

{% if can_pay %}
<section class="pf-card pf-form pf-section">
  <h2 class="pf-h2">{% trans "Confirm a payment" %}</h2>
  <p class="pf-muted">{% trans "Only confirm money you have actually paid. PFMS never moves money for you." %}</p>
  <form method="post" action="{% url 'payments:occurrence_confirm' occ.pk %}" novalidate data-once>
    {% csrf_token %}
    {% include "accounts/_form_errors.html" with form=confirm_form %}
    {{ confirm_form.submission_token }}
    {% if confirm_form.bill_amount %}{% include "accounts/_field.html" with field=confirm_form.bill_amount %}{% endif %}
    {% include "accounts/_field.html" with field=confirm_form.amount %}
    {% if occ.remaining %}<button type="button" class="pf-link-btn" data-fill-target="id_amount" data-fill-value="{{ occ.remaining|stringformat:'.2f' }}">{% blocktrans with r=occ.remaining|inr %}Pay the full remaining {{ r }}{% endblocktrans %}</button>{% endif %}
    {% include "accounts/_field.html" with field=confirm_form.paid_on %}
    {% include "accounts/_field.html" with field=confirm_form.note optional=True %}
    <button type="submit" class="btn pf-btn pf-btn-primary pf-btn-inline"><i class="bi bi-check2-circle"></i> {% trans "Confirm payment" %}</button>
  </form>
</section>
{% endif %}

{% if can_edit_bill %}
<details class="pf-card pf-form pf-section">
  <summary class="pf-h2 pf-summary">{% trans "Update bill amount" %}</summary>
  <form method="post" action="{% url 'payments:occurrence_bill' occ.pk %}" novalidate data-once>
    {% csrf_token %}
    {% include "accounts/_form_errors.html" with form=bill_form %}
    {% include "accounts/_field.html" with field=bill_form.amount %}
    <button type="submit" class="btn pf-btn pf-btn-secondary pf-btn-inline">{% trans "Save bill amount" %}</button>
  </form>
</details>
{% endif %}

{% if can_pay %}
<section class="pf-card pf-form pf-section">
  <h2 class="pf-h2">{% trans "Remind me later" %}</h2>
  {% if snoozed %}<p class="pf-muted">{% blocktrans with t=occ.snoozed_until|date:"j M, g:i A" %}Reminders are paused until {{ t }}. The due date has not changed.{% endblocktrans %}</p>{% endif %}
  <form method="post" action="{% url 'payments:occurrence_snooze' occ.pk %}" class="pf-inline-form" data-once>
    {% csrf_token %}
    {{ snooze_form.when }}
    <button type="submit" class="btn pf-btn pf-btn-secondary pf-btn-inline">{% trans "Pause reminders" %}</button>
  </form>
</section>
{% endif %}

<section class="pf-section">
  <h2 class="pf-h2">{% trans "Confirmation history" %}</h2>
  {% if confirmations %}
  <div class="pf-card pf-list">
    {% for conf in confirmations %}
    <div class="pf-row pf-row-static{% if conf.is_reversed %} is-reversed{% endif %}">
      <span class="pf-row-icon"><i class="bi bi-{% if conf.is_reversed %}arrow-counterclockwise{% else %}check-circle{% endif %}" aria-hidden="true"></i></span>
      <span class="pf-row-main">
        <span class="pf-row-title">{{ conf.amount|inr }}</span>
        <span class="pf-row-sub">{% blocktrans with d=conf.paid_on|date:"j M Y" %}Paid on {{ d }}{% endblocktrans %}{% if conf.note %} · {{ conf.note }}{% endif %}{% if conf.is_reversed %} · <span class="pf-badge pf-tone-grey">{% trans "Undone" %}</span>{% endif %}</span>
      </span>
      {% if not conf.is_reversed %}
      <form method="post" action="{% url 'payments:confirmation_undo' conf.pk %}" data-confirm="{% trans 'Undo this confirmation? It will stay in your history as undone.' %}">{% csrf_token %}<button type="submit" class="btn pf-btn pf-btn-secondary pf-btn-inline"><i class="bi bi-arrow-counterclockwise"></i> {% trans "Undo" %}</button></form>
      {% endif %}
    </div>
    {% endfor %}
  </div>
  {% else %}<div class="pf-card pf-empty"><p class="pf-muted">{% trans "No payments confirmed yet." %}</p></div>{% endif %}
</section>
{% endblock %}
'''

FILES["templates/payments/schedule.html"] = r'''
{% extends "base_app.html" %}{% load i18n pf_extras %}
{% block title %}{% trans "Monthly schedule" %}{% endblock %}
{% block content %}
<div class="pf-page-head">
  <h1 class="pf-h1">{% trans "Monthly schedule" %}</h1>
  <div class="pf-monthnav">
    <a class="pf-icon-btn" href="?month={{ prev_month }}" aria-label="{% trans 'Previous month' %}"><i class="bi bi-chevron-left"></i></a>
    <strong>{{ month_date|date:"F Y" }}</strong>
    <a class="pf-icon-btn" href="?month={{ next_month }}" aria-label="{% trans 'Next month' %}"><i class="bi bi-chevron-right"></i></a>
    {% if not is_current %}<a class="pf-link-soft" href="{% url 'payments:schedule' %}">{% trans "This month" %}</a>{% endif %}
  </div>
</div>

<div class="pf-stats">
  <div class="pf-card pf-stat"><span>{% trans "Scheduled this month" %}</span><strong>{{ tt.totals.scheduled|inr }}</strong>{% if tt.totals.estimated %}<em>{% blocktrans with e=tt.totals.estimated|inr %}includes {{ e }} estimated{% endblocktrans %}</em>{% endif %}</div>
  <div class="pf-card pf-stat"><span>{% trans "Confirmed paid" %}</span><strong class="pf-green">{{ tt.totals.paid|inr }}</strong></div>
  <div class="pf-card pf-stat"><span>{% trans "Remaining to confirm" %}</span><strong>{{ tt.totals.remaining|inr }}</strong>{% if tt.totals.unknown_count %}<em>{% blocktrans with n=tt.totals.unknown_count %}+ {{ n }} bill(s) with amount to be confirmed{% endblocktrans %}</em>{% endif %}</div>
</div>

{% if tt.previous.items %}
<section class="pf-section">
  <h2 class="pf-h2">{% trans "Earlier payments not yet confirmed" %}</h2>
  <p class="pf-muted">{% blocktrans with r=tt.previous.remaining_total|inr %}{{ r }} from earlier months. This is kept separate from this month's totals.{% endblocktrans %}</p>
  <div class="pf-card pf-list">{% for o in tt.previous.items %}{% include "payments/_occurrence_row.html" with o=o %}{% endfor %}</div>
</section>
{% endif %}

{% for g in tt.groups %}
<section class="pf-section">
  <div class="pf-daygroup-head">
    <h2 class="pf-h2">{{ g.date|date:"l, j F" }}</h2>
    <div class="pf-daygroup-total"><strong>{{ g.scheduled|inr }}</strong><span>{% blocktrans with c=g.cumulative|inr %}Needed by this date: {{ c }}{% endblocktrans %}</span></div>
  </div>
  <div class="pf-card pf-list">{% for o in g.items %}{% include "payments/_occurrence_row.html" with o=o show_seq=True %}{% endfor %}</div>
</section>
{% empty %}
<div class="pf-card pf-empty"><i class="bi bi-calendar3" aria-hidden="true"></i><p class="pf-muted">{% trans "No payments are scheduled for this month." %}</p></div>
{% endfor %}
{% endblock %}
'''

FILES["templates/loans/loan_list.html"] = r'''
{% extends "base_app.html" %}{% load i18n pf_extras %}
{% block title %}{% trans "Loans" %}{% endblock %}
{% block content %}
<div class="pf-page-head">
  <h1 class="pf-h1">{% trans "Loans" %}</h1>
  <a class="btn pf-btn pf-btn-primary pf-btn-inline" href="{% url 'payments:commitment_new' %}?category=LOAN_EMI"><i class="bi bi-plus-lg"></i> {% trans "Add loan" %}</a>
</div>
{% if active %}
<div class="pf-grid">
  {% for loan, s in active %}{% include "loans/_loan_card.html" %}{% endfor %}
</div>
{% else %}
<div class="pf-card pf-empty"><i class="bi bi-bank" aria-hidden="true"></i><h2 class="pf-h2">{% trans "No loans yet" %}</h2>
  <p class="pf-muted">{% trans "Add a loan or EMI to see its installment schedule and progress." %}</p>
  <a class="btn pf-btn pf-btn-primary pf-btn-inline" href="{% url 'payments:commitment_new' %}?category=LOAN_EMI">{% trans "Add a loan" %}</a></div>
{% endif %}
{% if inactive %}<details class="pf-section"><summary class="pf-h2 pf-summary">{% trans "Deactivated loans" %} ({{ inactive|length }})</summary><div class="pf-grid">{% for loan, s in inactive %}{% include "loans/_loan_card.html" %}{% endfor %}</div></details>{% endif %}
<p class="pf-muted">{% trans "Figures count scheduled installments only. They are not your outstanding loan balance." %}</p>
{% endblock %}
'''

FILES["templates/loans/_loan_card.html"] = r'''
{% load i18n pf_extras %}
<a class="pf-card pf-commit{% if not loan.is_active %} is-inactive{% endif %}" href="{% url 'loans:loan_detail' loan.pk %}">
  <div class="pf-commit-head"><span class="pf-row-icon"><i class="bi bi-bank" aria-hidden="true"></i></span>
    <div><div class="pf-row-title">{{ loan.title }}</div><div class="pf-row-sub">{{ loan.amount|inr }} {% trans "per month" %}</div></div></div>
  <div class="pf-progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{{ s.progress_percent }}"><span style="width: {{ s.progress_percent }}%"></span></div>
  <div class="pf-row-sub">{% blocktrans with a=s.completed_count b=s.total %}{{ a }} of {{ b }} installments paid{% endblocktrans %}</div>
  {% if s.next_due %}<div class="pf-row-sub">{% trans "Next:" %} {{ s.next_due.due_date|date:"j M Y" }} {% include "payments/_status_badge.html" with status=s.next_due.status %}</div>
  {% elif s.finished %}<div class="pf-row-sub"><span class="pf-badge pf-tone-green"><i class="bi bi-check-circle-fill"></i> {% trans "All installments paid" %}</span></div>{% endif %}
</a>
'''

FILES["templates/loans/loan_detail.html"] = r'''
{% extends "base_app.html" %}{% load i18n pf_extras %}
{% block title %}{{ loan.title }}{% endblock %}
{% block content %}
<a class="pf-back" href="{% url 'loans:loan_list' %}"><i class="bi bi-arrow-left"></i> {% trans "Loans" %}</a>
<div class="pf-page-head">
  <h1 class="pf-h1">{{ loan.title }}{% if not loan.is_active %} <span class="pf-badge pf-tone-grey">{% trans "Deactivated" %}</span>{% endif %}</h1>
  <div class="pf-actions">
    <a class="btn pf-btn pf-btn-secondary pf-btn-inline" href="{% url 'payments:commitment_edit' loan.pk %}"><i class="bi bi-pencil"></i> {% trans "Edit" %}</a>
    {% if loan.is_active %}
    <form method="post" action="{% url 'payments:commitment_deactivate' loan.pk %}" data-confirm="{% trans 'Deactivate this loan? Future unconfirmed installments will be cancelled. Your history is kept.' %}">{% csrf_token %}<button class="btn pf-btn pf-btn-secondary pf-btn-inline" type="submit"><i class="bi bi-pause-circle"></i> {% trans "Deactivate" %}</button></form>
    {% else %}
    <form method="post" action="{% url 'payments:commitment_reactivate' loan.pk %}">{% csrf_token %}<button class="btn pf-btn pf-btn-primary pf-btn-inline" type="submit"><i class="bi bi-play-circle"></i> {% trans "Reactivate" %}</button></form>
    {% endif %}
  </div>
</div>

<div class="pf-card pf-section">
  <div class="pf-progress big" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{{ s.progress_percent }}"><span style="width: {{ s.progress_percent }}%"></span></div>
  <p class="pf-progress-text">{% blocktrans with a=s.completed_count b=s.total p=s.progress_percent %}{{ a }} of {{ b }} installments paid ({{ p }}%){% endblocktrans %}</p>
</div>

<div class="pf-stats">
  <div class="pf-card pf-stat"><span>{% trans "Installment amount" %}</span><strong>{{ loan.amount|inr }}</strong></div>
  <div class="pf-card pf-stat"><span>{% trans "Installments remaining" %}</span><strong>{{ s.remaining_count }}</strong></div>
  <div class="pf-card pf-stat"><span>{% trans "Remaining scheduled installments" %}</span><strong>{{ s.remaining_amount|inr }}</strong></div>
  <div class="pf-card pf-stat"><span>{% trans "Confirmed paid so far" %}</span><strong class="pf-green">{{ s.paid_amount|inr }}</strong></div>
</div>
<p class="pf-muted">{% trans "These figures count scheduled installments only. They are not your outstanding loan balance." %}</p>

{% if s.earlier_count and loan.is_active %}
<section class="pf-card pf-form pf-section">
  <h2 class="pf-h2">{% trans "Paid some installments earlier?" %}</h2>
  <p class="pf-muted">{% blocktrans with n=s.earlier_count %}{{ n }} earlier installments are not confirmed. If you already paid them on their due dates, you can mark them all as paid at once.{% endblocktrans %}</p>
  <form method="post" action="{% url 'loans:loan_confirm_earlier' loan.pk %}" data-once data-confirm="{% trans 'Mark all earlier installments as paid on their due dates?' %}">
    {% csrf_token %}
    <label class="pf-check"><input type="checkbox" name="agree"> {% trans "I confirm that I paid these installments on their due dates." %}</label>
    <button type="submit" class="btn pf-btn pf-btn-secondary pf-btn-inline">{% trans "Mark earlier installments as paid" %}</button>
  </form>
</section>
{% endif %}

<section class="pf-section">
  <h2 class="pf-h2">{% trans "Installments" %}</h2>
  <div class="pf-card pf-list">{% for o in s.occurrences %}{% include "payments/_occurrence_row.html" with o=o show_seq=True %}{% empty %}<p class="pf-muted pf-pad">{% trans "No installments are scheduled." %}</p>{% endfor %}</div>
</section>
{% endblock %}
'''

# ================================================================== static
FILES["static/css/app_pages.css"] = r'''
.pf-shell { min-height: 100vh; }
.pf-sidebar { display: none; position: fixed; inset: 0 auto 0 0; width: 260px; background: #fff; border-right: 1px solid var(--pf-border); padding: 24px 16px; flex-direction: column; gap: 28px; z-index: 20; }
.pf-sidebar .pf-brand { margin-bottom: 0; }
.pf-nav { display: flex; flex-direction: column; gap: 4px; }
.pf-nav-link { display: flex; align-items: center; gap: 12px; min-height: 48px; padding: 0 14px; border-radius: 12px; color: var(--pf-charcoal); font-weight: 600; text-decoration: none; }
.pf-nav-link i { font-size: 1.2rem; }
.pf-nav-link:hover { background: var(--pf-bg); color: var(--pf-charcoal); }
.pf-nav-link.active { background: var(--pf-green-pale); color: var(--pf-green); }
.pf-nav-link.is-disabled, .pf-bottomnav .is-disabled { opacity: .45; cursor: not-allowed; }
.pf-nav-link.is-disabled:hover { background: transparent; }
.pf-main { min-height: 100vh; }
.pf-topbar { position: sticky; top: 0; z-index: 10; display: flex; align-items: center; justify-content: space-between; padding: 10px 16px; background: rgba(247, 248, 250, .92); backdrop-filter: blur(8px); border-bottom: 1px solid var(--pf-border); }
.pf-top-brand { display: flex; align-items: center; gap: 10px; }
.pf-brand-mark.sm { width: 34px; height: 34px; border-radius: 10px; font-size: 1rem; }
.pf-top-actions { display: flex; align-items: center; gap: 8px; margin-left: auto; }
.pf-icon-btn { width: 44px; height: 44px; border-radius: 12px; border: 1px solid var(--pf-border); background: #fff; color: var(--pf-charcoal); display: inline-grid; place-items: center; text-decoration: none; font-size: 1.1rem; }
.pf-icon-btn:disabled { opacity: .5; }
.pf-avatar { list-style: none; cursor: pointer; width: 44px; height: 44px; border-radius: 50%; background: var(--pf-charcoal); color: #fff; display: grid; place-items: center; font-weight: 800; }
.pf-avatar::-webkit-details-marker { display: none; }
.pf-menu { position: relative; }
.pf-menu-panel { position: absolute; right: 0; top: 52px; min-width: 190px; background: #fff; border: 1px solid var(--pf-border); border-radius: 14px; box-shadow: var(--pf-shadow); padding: 8px; }
.pf-menu-name { padding: 8px 10px; font-weight: 700; }
.pf-menu-item { width: 100%; min-height: 44px; border: 0; background: transparent; text-align: left; padding: 0 10px; border-radius: 10px; font-weight: 600; color: var(--pf-charcoal); }
.pf-menu-item:hover { background: var(--pf-bg); }
.pf-content { max-width: 1040px; margin: 0 auto; padding: 20px 16px 110px; }
.pf-bottomnav { position: fixed; left: 0; right: 0; bottom: 0; z-index: 30; display: grid; grid-template-columns: repeat(5, 1fr); background: #fff; border-top: 1px solid var(--pf-border); padding: 6px 4px calc(6px + env(safe-area-inset-bottom)); }
.pf-bottomnav a, .pf-bottomnav span { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px; min-height: 56px; border-radius: 12px; color: var(--pf-muted); text-decoration: none; font-size: .72rem; font-weight: 600; }
.pf-bottomnav i { font-size: 1.3rem; }
.pf-bottomnav a.active { color: var(--pf-green); background: var(--pf-green-pale); }
@media (min-width: 992px) {
  .pf-sidebar { display: flex; }
  .pf-main { margin-left: 260px; }
  .pf-bottomnav, .pf-top-brand { display: none; }
  .pf-content { padding: 28px 32px 48px; }
}

.pf-page-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 18px; }
.pf-h1 { font-size: 1.6rem; font-weight: 800; margin: 0; }
.pf-h2 { font-size: 1.15rem; font-weight: 800; margin: 0 0 10px; }
.pf-summary { cursor: pointer; }
.pf-mb0 { margin-bottom: 0; }
.pf-muted { color: var(--pf-muted); }
.pf-green { color: var(--pf-green); }
.pf-pad { padding: 16px; margin: 0; }
.pf-section { margin-top: 26px; }
.pf-actions { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.pf-actions form { margin: 0; }
.pf-back { display: inline-flex; align-items: center; gap: 6px; color: var(--pf-muted); font-weight: 600; text-decoration: none; margin-bottom: 10px; min-height: 40px; }
.pf-back:hover { color: var(--pf-charcoal); }
.pf-btn-inline { width: auto; padding: 0 20px; gap: 8px; }
.pf-btn-secondary { background: #fff; border: 1.5px solid var(--pf-border); color: var(--pf-charcoal); }
.pf-btn-secondary:hover, .pf-btn-secondary:focus { background: var(--pf-bg); border-color: #cfd4da; color: var(--pf-charcoal); }
.pf-link-btn { border: 0; background: none; padding: 0 0 14px; color: var(--pf-charcoal); font-weight: 700; text-decoration: underline; text-underline-offset: 3px; }
.pf-messages { margin-bottom: 16px; }

.pf-card { background: var(--pf-card); border: 1px solid var(--pf-border); border-radius: var(--pf-radius); box-shadow: var(--pf-shadow); padding: 18px; }
.pf-form { padding: 22px; }
.pf-form [hidden] { display: none !important; }
.form-select.pf-input { min-height: 52px; border-radius: 12px; border: 1.5px solid var(--pf-border); font-size: 1rem; }
.form-select.pf-input:focus { border-color: var(--pf-charcoal); box-shadow: 0 0 0 4px rgba(32, 38, 36, .12); }
textarea.pf-input.form-control { padding-top: 12px; }
.pf-check { display: flex; gap: 10px; align-items: flex-start; margin-bottom: 14px; font-weight: 500; }
.pf-check input { width: 22px; height: 22px; margin-top: 2px; }
.pf-inline-form { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.pf-inline-form select { max-width: 260px; }

.pf-list { padding: 4px; }
.pf-row { display: flex; align-items: center; gap: 14px; padding: 14px; border-radius: 12px; text-decoration: none; color: var(--pf-charcoal); min-height: 64px; }
a.pf-row:hover { background: var(--pf-bg); color: var(--pf-charcoal); }
.pf-row + .pf-row { border-top: 1px solid var(--pf-border); border-radius: 0; }
.pf-row-static form { margin: 0; }
.pf-row.is-reversed { opacity: .6; }
.pf-row-icon { width: 44px; height: 44px; border-radius: 12px; background: var(--pf-bg); display: grid; place-items: center; flex: none; font-size: 1.2rem; }
.pf-row-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.pf-row-title { font-weight: 700; }
.pf-row-sub { color: var(--pf-muted); font-size: .9rem; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.pf-row-amount { text-align: right; display: flex; flex-direction: column; align-items: flex-end; gap: 2px; }
.pf-amount { font-weight: 800; font-size: 1.15rem; }
.pf-amount-sub { color: var(--pf-green); font-size: .85rem; font-weight: 600; }
.pf-amount-unknown { color: var(--pf-amber); font-weight: 700; font-size: .9rem; }
.pf-tag { display: inline-block; background: var(--pf-amber-pale); color: #92400E; border-radius: 6px; padding: 1px 8px; font-size: .75rem; font-weight: 700; }

.pf-badge { display: inline-flex; align-items: center; gap: 5px; border-radius: 999px; padding: 3px 10px; font-size: .8rem; font-weight: 700; white-space: nowrap; }
.pf-tone-green { background: var(--pf-green-pale); color: var(--pf-green); }
.pf-tone-red { background: var(--pf-red-pale); color: var(--pf-red); }
.pf-tone-amber { background: var(--pf-amber-pale); color: #B45309; }
.pf-tone-grey { background: #EEF0F3; color: var(--pf-muted); }

.pf-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 14px; margin-top: 14px; }
.pf-commit { display: flex; flex-direction: column; gap: 10px; text-decoration: none; color: var(--pf-charcoal); }
.pf-commit:hover { color: var(--pf-charcoal); border-color: #cfd4da; }
.pf-commit.is-inactive { opacity: .7; }
.pf-commit-head { display: flex; gap: 12px; align-items: center; }
.pf-commit-amount { font-size: 1.5rem; font-weight: 800; }
.pf-chips { display: flex; gap: 8px; overflow-x: auto; padding: 4px 0; margin-top: 22px; }
.pf-chip { white-space: nowrap; min-height: 44px; display: inline-flex; align-items: center; padding: 0 16px; border-radius: 999px; border: 1.5px solid var(--pf-border); background: #fff; color: var(--pf-charcoal); font-weight: 600; text-decoration: none; }
.pf-chip.active { background: var(--pf-charcoal); border-color: var(--pf-charcoal); color: #fff; }
.pf-empty { text-align: center; padding: 36px 18px; display: flex; flex-direction: column; align-items: center; gap: 8px; }
.pf-empty > i { font-size: 2.4rem; color: var(--pf-muted); }

.pf-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 14px; margin-bottom: 14px; }
.pf-stat { display: flex; flex-direction: column; gap: 4px; }
.pf-stat span { color: var(--pf-muted); font-weight: 600; font-size: .9rem; }
.pf-stat strong { font-size: 1.75rem; font-weight: 800; line-height: 1.2; }
.pf-stat em { font-style: normal; color: var(--pf-muted); font-size: .82rem; }
.pf-facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 16px; margin-bottom: 12px; }
.pf-facts span { display: block; color: var(--pf-muted); font-size: .85rem; font-weight: 600; }

.pf-progress { height: 10px; background: #EEF0F3; border-radius: 999px; overflow: hidden; }
.pf-progress.big { height: 16px; }
.pf-progress span { display: block; height: 100%; background: var(--pf-green); border-radius: 999px; }
.pf-progress-text { margin: 10px 0 0; font-weight: 700; }

.pf-monthnav { display: flex; align-items: center; gap: 10px; }
.pf-monthnav strong { min-width: 150px; text-align: center; font-size: 1.05rem; }
.pf-daygroup-head { display: flex; justify-content: space-between; align-items: flex-end; gap: 12px; flex-wrap: wrap; margin-bottom: 8px; }
.pf-daygroup-head .pf-h2 { margin: 0; }
.pf-daygroup-total { text-align: right; display: flex; flex-direction: column; }
.pf-daygroup-total strong { font-size: 1.2rem; }
.pf-daygroup-total span { color: var(--pf-muted); font-size: .85rem; }

@media (max-width: 575px) {
  .pf-row { flex-wrap: wrap; }
  .pf-row-amount { flex-direction: row; flex-wrap: wrap; align-items: center; gap: 8px; text-align: left; width: 100%; padding-left: 58px; }
  .pf-h1 { font-size: 1.4rem; }
}
'''

FILES["static/js/app.js"] = r'''
(function () {
  // Confirm dialogs and double-submit protection for forms.
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      var message = form.getAttribute("data-confirm");
      if (message && !window.confirm(message)) { event.preventDefault(); return; }
      if (form.hasAttribute("data-once")) {
        if (form.dataset.submitted === "1") { event.preventDefault(); return; }
        form.dataset.submitted = "1";
        form.querySelectorAll("button[type=submit]").forEach(function (b) { b.disabled = true; });
      }
    });
  });
  window.addEventListener("pageshow", function (event) {
    if (!event.persisted) { return; }
    document.querySelectorAll("form[data-once]").forEach(function (form) {
      form.dataset.submitted = "";
      form.querySelectorAll("button[type=submit]").forEach(function (b) { b.disabled = false; });
    });
  });

  // "Pay the full remaining amount" shortcut.
  document.querySelectorAll("[data-fill-target]").forEach(function (button) {
    button.addEventListener("click", function () {
      var input = document.getElementById(button.getAttribute("data-fill-target"));
      if (input) { input.value = button.getAttribute("data-fill-value"); input.focus(); }
    });
  });

  // Add / edit payment form: show only the fields that matter.
  var form = document.querySelector("[data-commitment-form]");
  if (!form) { return; }
  var category = form.querySelector("#id_category");
  var frequency = form.querySelector("#id_frequency");
  var amountType = form.querySelector("#id_amount_type");
  function show(selector, visible) {
    form.querySelectorAll(selector).forEach(function (el) { el.hidden = !visible; });
  }
  function update() {
    var loan = category.value === "LOAN_EMI";
    if (loan) {
      frequency.value = "MONTHLY";
      if (amountType.value === "UNKNOWN") { amountType.value = "FIXED"; }
    }
    Array.prototype.forEach.call(amountType.options, function (option) {
      if (option.value === "UNKNOWN") { option.disabled = loan; }
    });
    show("[data-hide-loan]", !loan);
    show("[data-recurring]", frequency.value !== "ONE_TIME");
    show("[data-amount]", amountType.value !== "UNKNOWN");
  }
  [category, frequency, amountType].forEach(function (el) { el.addEventListener("change", update); });
  update();
})();
'''

# ================================================================== tests
FILES["payments/testutils.py"] = r'''
import uuid
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model

from accounts.models import Profile

from . import services
from .models import Commitment

TODAY = date(2025, 6, 15)


def make_user(email, name="Test User"):
    user = get_user_model().objects.create_user(
        username=uuid.uuid4().hex, password="Sunrise#Lake47", first_name=name, email=email,
    )
    Profile.objects.create(user=user, email_normalized=email)
    return user


def make_commitment(user, today=TODAY, **overrides):
    data = {
        "user": user, "title": "Rent", "category": "RENT", "frequency": "MONTHLY", "amount_type": "FIXED",
        "amount": Decimal("10000"), "start_date": date(2025, 6, 5), "due_day": 5,
    }
    data.update(overrides)
    commitment = Commitment.objects.create(**data)
    services.sync_occurrences(commitment, today=today, include_past=True)
    return commitment
'''

FILES["payments/tests.py"] = r'''
import uuid
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from core.formatting import format_inr

from . import scheduling, services
from .forms import CommitmentForm
from .models import Commitment, PaymentConfirmation, PaymentOccurrence
from .status import status_for
from .testutils import TODAY, make_commitment, make_user
from .timetable import build_timetable


def d(y, m, day):
    return date(y, m, day)


def fresh(pk):
    return PaymentOccurrence.objects.with_paid().get(pk=pk)


class SchedulingTests(SimpleTestCase):
    def dates(self, **kw):
        args = dict(frequency="MONTHLY", start_date=d(2025, 1, 31), due_day=31, installment_count=None, end_date=None)
        args.update(kw)
        through = args.pop("through", d(2025, 12, 31))
        return [due for _seq, due in scheduling.schedule_for(
            args["frequency"], args["start_date"], args["due_day"], args["installment_count"], args["end_date"], through)]

    def test_month_end_clamps_and_does_not_drift(self):
        self.assertEqual(self.dates(through=d(2025, 5, 31)),
                         [d(2025, 1, 31), d(2025, 2, 28), d(2025, 3, 31), d(2025, 4, 30), d(2025, 5, 31)])

    def test_leap_year_february(self):
        self.assertEqual(self.dates(start_date=d(2024, 1, 29), due_day=29, through=d(2024, 3, 31)),
                         [d(2024, 1, 29), d(2024, 2, 29), d(2024, 3, 29)])
        self.assertEqual(self.dates(start_date=d(2025, 1, 29), due_day=29, through=d(2025, 3, 31))[1], d(2025, 2, 28))

    def test_yearly_on_leap_day(self):
        dates = self.dates(frequency="YEARLY", start_date=d(2024, 2, 29), due_day=29, through=d(2028, 12, 31))
        self.assertEqual(dates, [d(2024, 2, 29), d(2025, 2, 28), d(2026, 2, 28), d(2027, 2, 28), d(2028, 2, 29)])

    def test_quarterly(self):
        self.assertEqual(self.dates(frequency="QUARTERLY", through=d(2025, 12, 31)),
                         [d(2025, 1, 31), d(2025, 4, 30), d(2025, 7, 31), d(2025, 10, 31)])

    def test_first_due_date_rules(self):
        self.assertEqual(scheduling.first_due_date(d(2025, 1, 20), 5), d(2025, 2, 5))
        self.assertEqual(scheduling.first_due_date(d(2025, 1, 5), 5), d(2025, 1, 5))
        self.assertEqual(scheduling.first_due_date(d(2025, 1, 6), 5), d(2025, 2, 5))
        self.assertEqual(scheduling.first_due_date(d(2025, 2, 15), 31), d(2025, 2, 28))

    def test_loan_tenure_is_exact(self):
        rows = scheduling.schedule_for("MONTHLY", d(2025, 1, 10), 10, 12, None, d(2025, 1, 1))
        self.assertEqual(len(rows), 12)
        self.assertEqual([s for s, _ in rows], list(range(1, 13)))
        self.assertEqual(rows[-1][1], d(2025, 12, 10))

    def test_end_date_is_respected(self):
        self.assertEqual(self.dates(start_date=d(2025, 1, 10), due_day=10, end_date=d(2025, 3, 10)),
                         [d(2025, 1, 10), d(2025, 2, 10), d(2025, 3, 10)])

    def test_one_time_ignores_horizon(self):
        rows = scheduling.schedule_for("ONE_TIME", d(2030, 5, 1), None, None, None, d(2025, 1, 1))
        self.assertEqual(rows, [(1, d(2030, 5, 1))])

    def test_two_years_match_clamped_days(self):
        rows = scheduling.schedule_for("MONTHLY", d(2025, 1, 31), 31, 24, None, TODAY)
        for _seq, due in rows:
            self.assertEqual(due.day, min(31, scheduling.clamp_day(due.year, due.month, 31).day))


class FormattingTests(SimpleTestCase):
    def test_indian_grouping(self):
        self.assertEqual(format_inr(Decimal("1234567.5")), "₹12,34,567.50")
        self.assertEqual(format_inr(Decimal("999")), "₹999")
        self.assertEqual(format_inr(Decimal("1000")), "₹1,000")
        self.assertEqual(format_inr(Decimal("0")), "₹0")
        self.assertEqual(format_inr(None), "—")


class ScheduleServiceTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")

    def test_loan_creates_every_installment_once(self):
        loan = make_commitment(self.user, category="LOAN_EMI", title="Car loan", amount=Decimal("5000"),
                               start_date=d(2025, 1, 31), due_day=31, installment_count=6)
        expected = [d(2025, 1, 31), d(2025, 2, 28), d(2025, 3, 31), d(2025, 4, 30), d(2025, 5, 31), d(2025, 6, 30)]
        self.assertEqual(list(loan.occurrences.values_list("due_date", flat=True)), expected)
        self.assertEqual(list(loan.occurrences.values_list("sequence_number", flat=True)), [1, 2, 3, 4, 5, 6])
        services.sync_occurrences(loan, today=TODAY, include_past=True)
        self.assertEqual(loan.occurrences.count(), 6)

    def test_open_ended_horizon_and_extension_without_duplicates(self):
        rent = make_commitment(self.user)
        self.assertEqual(rent.occurrences.count(), 13)
        self.assertEqual(rent.occurrences.last().due_date, d(2026, 6, 5))
        services.extend_schedule(rent, d(2027, 1, 31), today=TODAY)
        self.assertEqual(rent.occurrences.count(), 20)
        services.extend_schedule(rent, d(2027, 1, 31), today=TODAY)
        self.assertEqual(rent.occurrences.count(), 20)

    def test_old_open_ended_start_does_not_create_years_of_history(self):
        rent = make_commitment(self.user, start_date=d(2023, 1, 5))
        self.assertEqual(rent.occurrences.first().due_date, d(2025, 5, 5))

    def test_unknown_amount_is_null_and_not_in_totals(self):
        make_commitment(self.user, title="Card", category="CREDIT_CARD", amount_type="UNKNOWN", amount=None,
                        start_date=d(2025, 7, 10), due_day=10)
        occ = PaymentOccurrence.objects.get(due_date=d(2025, 7, 10))
        self.assertIsNone(occ.expected_amount)
        tt = build_timetable(self.user, 2025, 7, TODAY)
        self.assertEqual(tt["totals"]["scheduled"], Decimal("0"))
        self.assertEqual(tt["totals"]["unknown_count"], 1)

    def test_zero_value_bill_needs_no_payment(self):
        make_commitment(self.user, amount=Decimal("0"), start_date=d(2025, 7, 5))
        occ = fresh(PaymentOccurrence.objects.get(due_date=d(2025, 7, 5)).pk)
        self.assertEqual(status_for(occ, TODAY).key, "no_payment_due")
        with self.assertRaises(ValidationError):
            services.confirm_payment(self.user, occ.pk, Decimal("10"), TODAY, today=TODAY)

    def test_edit_updates_only_future_unconfirmed_and_keeps_snapshots(self):
        rent = make_commitment(self.user)
        july = rent.occurrences.get(due_date=d(2025, 7, 5))
        services.confirm_payment(self.user, july.pk, Decimal("1000"), d(2025, 6, 14), today=TODAY)
        rent.title, rent.amount = "Home Rent", Decimal("12000")
        rent.save()
        services.sync_occurrences(rent, today=TODAY)
        june = rent.occurrences.get(due_date=d(2025, 6, 5))
        july.refresh_from_db()
        august = rent.occurrences.get(due_date=d(2025, 8, 5))
        self.assertEqual((june.title_snapshot, june.expected_amount), ("Rent", Decimal("10000")))
        self.assertEqual((july.title_snapshot, july.expected_amount), ("Rent", Decimal("10000")))
        self.assertEqual((august.title_snapshot, august.expected_amount), ("Home Rent", Decimal("12000")))

    def test_deactivate_and_reactivate_respect_history_and_tenure(self):
        loan = make_commitment(self.user, category="LOAN_EMI", title="Loan", amount=Decimal("5000"),
                               start_date=d(2025, 5, 10), due_day=10, installment_count=6)
        july = loan.occurrences.get(due_date=d(2025, 7, 10))
        services.confirm_payment(self.user, july.pk, Decimal("1000"), d(2025, 6, 14), today=TODAY)
        services.deactivate_commitment(self.user, loan.pk, today=TODAY)
        cancelled = set(loan.occurrences.filter(is_cancelled=True).values_list("due_date", flat=True))
        self.assertEqual(cancelled, {d(2025, 8, 10), d(2025, 9, 10), d(2025, 10, 10)})
        loan.refresh_from_db()
        loan.installment_count = 5
        loan.save()
        services.reactivate_commitment(self.user, loan.pk, today=TODAY)
        cancelled = set(loan.occurrences.filter(is_cancelled=True).values_list("due_date", flat=True))
        self.assertEqual(cancelled, {d(2025, 10, 10)})
        self.assertEqual(loan.occurrences.count(), 6)


class ConfirmationTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")
        self.rent = make_commitment(self.user)
        self.occ = self.rent.occurrences.get(due_date=d(2025, 6, 5))

    def pay(self, amount, **kw):
        return services.confirm_payment(self.user, self.occ.pk, Decimal(amount), kw.pop("paid_on", TODAY),
                                        today=TODAY, **kw)

    def test_partial_full_and_reversal(self):
        first, _ = self.pay("4000")
        status = status_for(fresh(self.occ.pk), TODAY)
        self.assertEqual((status.key, status.needs_attention), ("partial", True))
        with self.assertRaises(ValidationError):
            self.pay("7000")
        second, _ = self.pay("6000")
        self.assertEqual(status_for(fresh(self.occ.pk), TODAY).key, "paid")
        services.reverse_confirmation(self.user, second.pk)
        occ = fresh(self.occ.pk)
        self.assertEqual(occ.paid_total, Decimal("4000"))
        self.assertEqual(status_for(occ, TODAY).key, "partial")
        _conf, changed = services.reverse_confirmation(self.user, second.pk)
        self.assertFalse(changed)
        self.assertEqual(fresh(self.occ.pk).paid_total, Decimal("4000"))
        self.assertEqual(PaymentConfirmation.objects.filter(occurrence=self.occ).count(), 2)

    def test_repeated_token_creates_one_confirmation(self):
        token = uuid.uuid4()
        first, created_first = self.pay("500", token=token)
        again, created_again = self.pay("500", token=token)
        self.assertTrue(created_first)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(PaymentConfirmation.objects.count(), 1)

    def test_token_cannot_be_reused_by_another_user(self):
        token = uuid.uuid4()
        self.pay("500", token=token)
        other = make_user("b@example.com")
        other_occ = make_commitment(other).occurrences.get(due_date=d(2025, 6, 5))
        with self.assertRaises(ValidationError):
            services.confirm_payment(other, other_occ.pk, Decimal("100"), TODAY, token=token, today=TODAY)

    def test_future_date_and_extra_decimals_rejected(self):
        with self.assertRaises(ValidationError):
            self.pay("100", paid_on=TODAY + timedelta(days=1))
        with self.assertRaises(ValidationError):
            self.pay("10.005")
        with self.assertRaises(ValidationError):
            self.pay("0")

    def test_estimated_bill_becomes_actual_and_keeps_estimate(self):
        make_commitment(self.user, title="Power", category="UTILITY", amount_type="ESTIMATED", amount=Decimal("1000"))
        occ = PaymentOccurrence.objects.get(title_snapshot="Power", due_date=d(2025, 6, 5))
        services.confirm_payment(self.user, occ.pk, Decimal("1300"), TODAY, bill_amount=Decimal("1300"), today=TODAY)
        occ = fresh(occ.pk)
        self.assertEqual((occ.expected_amount, occ.original_estimate, occ.amount_type),
                         (Decimal("1300"), Decimal("1000"), "ACTUAL"))
        self.assertEqual(status_for(occ, TODAY).key, "paid")

    def test_unknown_amount_needs_bill_amount(self):
        make_commitment(self.user, title="Card", category="CREDIT_CARD", amount_type="UNKNOWN", amount=None)
        occ = PaymentOccurrence.objects.get(title_snapshot="Card", due_date=d(2025, 6, 5))
        with self.assertRaises(ValidationError):
            services.confirm_payment(self.user, occ.pk, Decimal("100"), TODAY, today=TODAY)
        services.confirm_payment(self.user, occ.pk, Decimal("1000"), TODAY, bill_amount=Decimal("2500"), today=TODAY)
        occ = fresh(occ.pk)
        self.assertEqual((occ.expected_amount, occ.amount_type, occ.original_estimate), (Decimal("2500"), "ACTUAL", None))
        self.assertEqual(status_for(occ, TODAY).key, "partial")
        with self.assertRaises(ValidationError):
            services.set_actual_amount(self.user, occ.pk, Decimal("500"))

    def test_zero_bill_can_be_recorded_for_unknown_amount(self):
        make_commitment(self.user, title="Card", category="CREDIT_CARD", amount_type="UNKNOWN", amount=None)
        occ = PaymentOccurrence.objects.get(title_snapshot="Card", due_date=d(2025, 6, 5))
        services.set_actual_amount(self.user, occ.pk, Decimal("0"))
        self.assertEqual(status_for(fresh(occ.pk), TODAY).key, "no_payment_due")

    def test_fixed_amount_cannot_be_changed(self):
        with self.assertRaises(ValidationError):
            services.set_actual_amount(self.user, self.occ.pk, Decimal("5"))

    def test_other_user_cannot_touch_records(self):
        other = make_user("b@example.com")
        confirmation, _ = self.pay("100")
        with self.assertRaises(Http404):
            services.confirm_payment(other, self.occ.pk, Decimal("100"), TODAY, today=TODAY)
        with self.assertRaises(Http404):
            services.reverse_confirmation(other, confirmation.pk)
        with self.assertRaises(Http404):
            services.deactivate_commitment(other, self.rent.pk)

    def test_confirm_earlier_installments(self):
        loan = make_commitment(self.user, category="LOAN_EMI", title="Loan", amount=Decimal("5000"),
                               start_date=d(2025, 3, 10), due_day=10, installment_count=6)
        count = services.confirm_earlier_installments(self.user, loan.pk, today=TODAY)
        self.assertEqual(count, 4)  # Mar, Apr, May, Jun 10
        self.assertEqual(services.confirm_earlier_installments(self.user, loan.pk, today=TODAY), 0)


class SnoozeTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")
        self.occ = make_commitment(self.user).occurrences.get(due_date=d(2025, 6, 5))

    def test_snooze_never_changes_due_date_and_expires(self):
        now = timezone.now()
        until = services.snooze_until_for("3h", now)
        services.snooze_occurrence(self.user, self.occ.pk, until, now=now)
        self.occ.refresh_from_db()
        self.assertEqual(self.occ.due_date, d(2025, 6, 5))
        self.assertTrue(timezone.is_aware(self.occ.snoozed_until))
        self.assertTrue(services.is_snoozed(self.occ, now))
        self.assertFalse(services.is_snoozed(self.occ, until + timedelta(seconds=1)))

    def test_tomorrow_choice_is_nine_am_local(self):
        until = timezone.localtime(services.snooze_until_for("tomorrow"))
        self.assertEqual((until.hour, until.minute), (9, 0))
        self.assertEqual(until.date(), timezone.localdate() + timedelta(days=1))

    def test_invalid_snooze_times_rejected(self):
        now = timezone.now()
        with self.assertRaises(ValidationError):
            services.snooze_occurrence(self.user, self.occ.pk, now - timedelta(hours=1), now=now)
        with self.assertRaises(ValidationError):
            services.snooze_occurrence(self.user, self.occ.pk, now + timedelta(days=40), now=now)


class ConstraintAndOwnershipTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")
        self.other = make_user("b@example.com")
        self.rent = make_commitment(self.user)
        self.occ = self.rent.occurrences.first()

    def occurrence_kwargs(self, **kw):
        data = dict(commitment=self.rent, user=self.user, due_date=d(2030, 1, 5), amount_type="FIXED",
                    expected_amount=Decimal("10"), title_snapshot="Rent", category_snapshot="RENT")
        data.update(kw)
        return data

    def test_duplicate_occurrence_rejected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            PaymentOccurrence.objects.create(**self.occurrence_kwargs(due_date=self.occ.due_date))

    def test_unknown_commitment_cannot_have_amount(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Commitment.objects.create(user=self.user, title="X", category="OTHER", frequency="MONTHLY",
                                      amount_type="UNKNOWN", amount=Decimal("5"), start_date=TODAY, due_day=5)

    def test_confirmation_amount_must_be_positive(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            PaymentConfirmation.objects.create(occurrence=self.occ, user=self.user, amount=Decimal("0"), paid_on=TODAY)

    def test_ownership_is_enforced_on_save(self):
        with self.assertRaises(ValidationError):
            PaymentOccurrence.objects.create(**self.occurrence_kwargs(user=self.other))
        with self.assertRaises(ValidationError):
            PaymentConfirmation.objects.create(occurrence=self.occ, user=self.other, amount=Decimal("5"), paid_on=TODAY)


class TimetableTests(TestCase):
    def test_same_date_grouping_cumulative_and_previous_block(self):
        user = make_user("a@example.com")
        rent = make_commitment(user)
        make_commitment(user, title="Water", category="UTILITY", amount=Decimal("1500"), start_date=d(2025, 7, 5))
        make_commitment(user, title="Insurance", category="OTHER", amount=Decimal("3000"),
                        start_date=d(2025, 7, 20), due_day=20)
        july_rent = rent.occurrences.get(due_date=d(2025, 7, 5))
        services.confirm_payment(user, july_rent.pk, Decimal("4000"), TODAY, today=TODAY)
        tt = build_timetable(user, 2025, 7, TODAY)
        first, second = tt["groups"]
        self.assertEqual((len(first["items"]), first["scheduled"], first["cumulative"]), (2, Decimal("11500"), Decimal("11500")))
        self.assertEqual((second["scheduled"], second["cumulative"]), (Decimal("3000"), Decimal("14500")))
        self.assertEqual((tt["totals"]["scheduled"], tt["totals"]["paid"], tt["totals"]["remaining"]),
                         (Decimal("14500"), Decimal("4000"), Decimal("10500")))
        self.assertEqual(len(tt["previous"]["items"]), 1)
        self.assertEqual(tt["previous"]["remaining_total"], Decimal("10000"))

    def test_other_users_data_is_never_included(self):
        mine, theirs = make_user("a@example.com"), make_user("b@example.com")
        make_commitment(theirs, start_date=d(2025, 7, 5))
        self.assertEqual(build_timetable(mine, 2025, 7, TODAY)["groups"], [])


class CommitmentFormTests(TestCase):
    def data(self, **kw):
        base = {"title": "Test", "category": "RENT", "frequency": "MONTHLY", "amount_type": "FIXED", "amount": "1000",
                "start_date": "2025-03-17", "due_day": "", "installment_count": "", "end_date": "",
                "payment_method_nickname": "", "debit_time": "", "notes": ""}
        base.update(kw)
        return base

    def test_blank_due_day_uses_start_day(self):
        form = CommitmentForm(self.data())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.instance.due_day, 17)

    def test_one_time_clears_recurring_fields(self):
        form = CommitmentForm(self.data(frequency="ONE_TIME", due_day="7", installment_count="3"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual((form.instance.due_day, form.instance.installment_count), (None, None))

    def test_unknown_amount_clears_amount(self):
        form = CommitmentForm(self.data(amount_type="UNKNOWN", amount="500"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.instance.amount)

    def test_loan_rules(self):
        self.assertIn("installment_count", CommitmentForm(self.data(category="LOAN_EMI")).errors)
        self.assertIn("amount_type", CommitmentForm(self.data(category="LOAN_EMI", installment_count="6",
                                                              amount_type="UNKNOWN")).errors)
        self.assertIn("frequency", CommitmentForm(self.data(category="LOAN_EMI", installment_count="6",
                                                            frequency="YEARLY")).errors)

    def test_end_before_start_rejected(self):
        self.assertIn("end_date", CommitmentForm(self.data(end_date="2025-01-01")).errors)

    def test_card_number_in_nickname_rejected(self):
        self.assertIn("payment_method_nickname",
                      CommitmentForm(self.data(payment_method_nickname="4111 1111 1111 1111")).errors)


class PaymentViewTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user = make_user("a@example.com")
        self.other = make_user("b@example.com")
        self.client.force_login(self.user)

    def bill(self, user=None, **kw):
        data = dict(today=self.today, title="Electricity", category="UTILITY", amount=Decimal("1200"),
                    start_date=self.today, due_day=self.today.day)
        data.update(kw)
        return make_commitment(user or self.user, **data)

    def test_pages_require_login(self):
        self.client.logout()
        for name, args in [("commitment_list", []), ("commitment_new", []), ("schedule", []),
                           ("commitment_detail", [1]), ("occurrence_detail", [1])]:
            response = self.client.get(reverse(f"payments:{name}", args=args))
            self.assertEqual(response.status_code, 302, name)
            self.assertIn(reverse("accounts:login"), response["Location"])

    def test_create_commitment_builds_schedule(self):
        data = {"title": "Electricity", "category": "UTILITY", "frequency": "MONTHLY", "amount_type": "ESTIMATED",
                "amount": "1800", "start_date": self.today.isoformat(), "due_day": "", "installment_count": "",
                "end_date": "", "payment_method_nickname": "", "debit_time": "", "notes": ""}
        response = self.client.post(reverse("payments:commitment_new"), data)
        commitment = Commitment.objects.get()
        self.assertRedirects(response, reverse("payments:commitment_detail", args=[commitment.pk]))
        self.assertEqual(commitment.user, self.user)
        self.assertGreaterEqual(commitment.occurrences.count(), 12)

    def test_create_loan_redirects_to_loan_page(self):
        data = {"title": "Car loan", "category": "LOAN_EMI", "frequency": "MONTHLY", "amount_type": "FIXED",
                "amount": "5000", "start_date": self.today.isoformat(), "due_day": "", "installment_count": "6",
                "end_date": "", "payment_method_nickname": "", "debit_time": "", "notes": ""}
        response = self.client.post(reverse("payments:commitment_new"), data)
        loan = Commitment.objects.get()
        self.assertRedirects(response, reverse("loans:loan_detail", args=[loan.pk]))
        self.assertEqual(loan.occurrences.count(), 6)

    def test_invalid_loan_is_rejected(self):
        data = {"title": "Bad", "category": "LOAN_EMI", "frequency": "MONTHLY", "amount_type": "FIXED", "amount": "5000",
                "start_date": self.today.isoformat(), "due_day": "", "installment_count": "", "end_date": "",
                "payment_method_nickname": "", "debit_time": "", "notes": ""}
        response = self.client.post(reverse("payments:commitment_new"), data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Commitment.objects.count(), 0)

    def test_confirm_view_is_idempotent_for_repeated_submissions(self):
        occ = self.bill().occurrences.get(due_date=self.today)
        url = reverse("payments:occurrence_confirm", args=[occ.pk])
        payload = {"amount": "500", "paid_on": self.today.isoformat(), "note": "", "submission_token": str(uuid.uuid4())}
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(PaymentConfirmation.objects.count(), 1)

    def test_overpayment_shows_error_and_saves_nothing(self):
        occ = self.bill().occurrences.get(due_date=self.today)
        response = self.client.post(reverse("payments:occurrence_confirm", args=[occ.pk]), {
            "amount": "5000", "paid_on": self.today.isoformat(), "note": "", "submission_token": str(uuid.uuid4())})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "remaining amount")
        self.assertEqual(PaymentConfirmation.objects.count(), 0)

    def test_undo_view(self):
        occ = self.bill().occurrences.get(due_date=self.today)
        conf, _ = services.confirm_payment(self.user, occ.pk, Decimal("300"), self.today)
        response = self.client.post(reverse("payments:confirmation_undo", args=[conf.pk]))
        self.assertRedirects(response, reverse("payments:occurrence_detail", args=[occ.pk]))
        conf.refresh_from_db()
        self.assertTrue(conf.is_reversed)

    def test_users_cannot_see_or_change_each_others_records(self):
        theirs = self.bill(user=self.other)
        occ = theirs.occurrences.get(due_date=self.today)
        conf, _ = services.confirm_payment(self.other, occ.pk, Decimal("100"), self.today)
        checks = [
            ("get", reverse("payments:commitment_detail", args=[theirs.pk])),
            ("get", reverse("payments:commitment_edit", args=[theirs.pk])),
            ("get", reverse("payments:occurrence_detail", args=[occ.pk])),
            ("post", reverse("payments:occurrence_confirm", args=[occ.pk])),
            ("post", reverse("payments:occurrence_bill", args=[occ.pk])),
            ("post", reverse("payments:occurrence_snooze", args=[occ.pk])),
            ("post", reverse("payments:confirmation_undo", args=[conf.pk])),
            ("post", reverse("payments:commitment_deactivate", args=[theirs.pk])),
        ]
        for method, url in checks:
            response = getattr(self.client, method)(url)
            self.assertEqual(response.status_code, 404, url)
        conf.refresh_from_db()
        self.assertFalse(conf.is_reversed)

    def test_schedule_page_handles_bad_month(self):
        self.bill()
        for month in ["", "abc", "2025-13", "1900-01"]:
            self.assertEqual(self.client.get(reverse("payments:schedule"), {"month": month}).status_code, 200)

    def test_list_shows_payment_needing_confirmation(self):
        self.bill()
        response = self.client.get(reverse("payments:commitment_list"))
        self.assertContains(response, "Needs your confirmation")
        self.assertContains(response, "Electricity")
'''

FILES["loans/tests.py"] = r'''
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from payments import scheduling
from payments.models import PaymentConfirmation
from payments.testutils import make_commitment, make_user


class LoanViewTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user = make_user("a@example.com")
        self.client.force_login(self.user)
        year, month = scheduling.shift_month(self.today.year, self.today.month, -3)
        self.loan = make_commitment(
            self.user, today=self.today, category="LOAN_EMI", title="Home loan", amount=Decimal("5000"),
            start_date=self.today.replace(year=year, month=month, day=5), due_day=5, installment_count=6,
        )

    def test_detail_page_never_claims_principal(self):
        response = self.client.get(reverse("loans:loan_detail", args=[self.loan.pk]))
        self.assertContains(response, "outstanding loan balance")
        self.assertContains(response, "Remaining scheduled installments")
        self.assertContains(response, "of 6 installments paid")

    def test_list_page(self):
        response = self.client.get(reverse("loans:loan_list"))
        self.assertContains(response, "Home loan")

    def test_earlier_installments_need_the_checkbox(self):
        url = reverse("loans:loan_confirm_earlier", args=[self.loan.pk])
        self.client.post(url)
        self.assertEqual(PaymentConfirmation.objects.count(), 0)
        past = self.loan.occurrences.filter(due_date__lt=self.today).count()
        self.client.post(url, {"agree": "on"})
        self.assertEqual(PaymentConfirmation.objects.count(), past)
        self.assertGreaterEqual(past, 3)

    def test_other_user_gets_404(self):
        other = make_user("b@example.com")
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("loans:loan_detail", args=[self.loan.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("loans:loan_confirm_earlier", args=[self.loan.pk]),
                                          {"agree": "on"}).status_code, 404)
        self.assertEqual(PaymentConfirmation.objects.count(), 0)

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("loans:loan_list")).status_code, 302)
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
if "# >>> PFMS PAYMENTS" not in settings_path.read_text():
    block = r'''

# >>> PFMS PAYMENTS (managed block) >>>
# SQLite: take the write lock when a transaction starts and wait up to 20 s,
# so two simultaneous financial writes queue up instead of failing.
if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    DATABASES["default"].setdefault("OPTIONS", {}).update({"transaction_mode": "IMMEDIATE", "timeout": 20})
# <<< PFMS PAYMENTS <<<
'''
    settings_path.write_text(settings_path.read_text().rstrip("\n") + "\n" + block)
    print("[ok] settings block appended")

if "# >>> PFMS PAYMENTS URLS" not in urls_path.read_text():
    block = r'''

# >>> PFMS PAYMENTS URLS (managed block) >>>
urlpatterns += [
    _path("payments/", _include("payments.urls")),
    _path("loans/", _include("loans.urls")),
]
# <<< PFMS PAYMENTS URLS <<<
'''
    urls_path.write_text(urls_path.read_text().rstrip("\n") + "\n" + block)
    print("[ok] urls block appended")


# ------------------------------------------------------------ run checks
def run(args, title):
    print(f"\n--- {title} ---")
    result = subprocess.run([sys.executable, "manage.py", *args], capture_output=True, text=True)
    output = (result.stdout + result.stderr).strip()
    print(output[-9000:])
    if result.returncode != 0:
        print(f"\nRESULT: FAILED at '{title}'. Later steps were not run. Paste this output.")
        sys.exit(1)


run(["check"], "system check")
run(["makemigrations", "payments"], "create payments migration")
run(["makemigrations", "--check", "--dry-run"], "confirm no other model changes")
run(["migrate"], "apply migrations")
run(["test", "payments", "loans", "accounts"], "payments, loans and accounts tests")
print("\nRESULT: PASSED (checks, migration and all tests succeeded)")
