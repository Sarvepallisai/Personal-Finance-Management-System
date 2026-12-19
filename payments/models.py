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
    is_sample = models.BooleanField(default=False)  # created by "Add sample data"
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
    snooze_count = models.PositiveSmallIntegerField(default=0)  # lets a reminder return after each snooze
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
