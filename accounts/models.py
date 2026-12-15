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
