"""Sample data for demonstrations. Every row is marked is_sample so it can be removed cleanly."""
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from . import scheduling, services
from .models import Commitment


def _shift(today, months, day):
    year, month = scheduling.shift_month(today.year, today.month, months)
    return scheduling.clamp_day(year, month, day)


def has_sample(user):
    return Commitment.objects.filter(user=user, is_sample=True).exists()


@transaction.atomic
def load_sample_data(user, today=None):
    today = today or timezone.localdate()
    if has_sample(user):
        return 0

    def make(**kw):
        c = Commitment.objects.create(user=user, is_sample=True, **kw)
        services.sync_occurrences(c, today=today, include_past=True)
        return c

    def pay(commitment, due, amount, bill=None, paid_on=None):
        occ = commitment.occurrences.get(due_date=due)
        services.confirm_payment(user, occ.pk, Decimal(amount), paid_on or min(due, today),
                                 bill_amount=None if bill is None else Decimal(bill), today=today)

    loan = make(title=_("Home loan EMI"), category="LOAN_EMI", frequency="MONTHLY", amount_type="FIXED",
                amount=Decimal("18500"), start_date=_shift(today, -5, 5), due_day=5, installment_count=24,
                payment_method_nickname=_("Salary account"))
    past = list(loan.occurrences.filter(due_date__lt=today).order_by("due_date"))
    for occ in past[:-1]:  # the latest one is left for the person to confirm
        pay(loan, occ.due_date, "18500")

    rent = make(title=_("House rent"), category="RENT", frequency="MONTHLY", amount_type="FIXED",
                amount=Decimal("12000"), start_date=_shift(today, -1, 1), due_day=1)
    pay(rent, _shift(today, -1, 1), "12000")

    card = make(title=_("Credit card bill"), category="CREDIT_CARD", frequency="MONTHLY", amount_type="UNKNOWN",
                amount=None, start_date=_shift(today, -1, 18), due_day=18)
    pay(card, _shift(today, -1, 18), "3000", bill="7450")

    power = make(title=_("Electricity bill"), category="UTILITY", frequency="MONTHLY", amount_type="ESTIMATED",
                 amount=Decimal("1800"), start_date=_shift(today, -1, 10), due_day=10)
    pay(power, _shift(today, -1, 10), "2100", bill="2100")

    make(title=_("Car insurance"), category="OTHER", frequency="YEARLY", amount_type="FIXED",
         amount=Decimal("14200"), start_date=(d45 := date.fromordinal(today.toordinal() + 45)), due_day=d45.day)
    make(title=_("School fees"), category="OTHER", frequency="QUARTERLY", amount_type="FIXED",
         amount=Decimal("9000"), start_date=(d12 := date.fromordinal(today.toordinal() + 12)), due_day=d12.day)
    return 6
