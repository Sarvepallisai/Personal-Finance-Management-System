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
