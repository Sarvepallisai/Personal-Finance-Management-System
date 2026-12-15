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
