"""Read-only consistency checks for the financial tables."""
from django.db.models import DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce

from .models import ZERO, Category, Commitment, PaymentConfirmation, PaymentOccurrence


def find_problems():
    from accounts.models import Profile
    from reminders.models import Notification

    problems = []
    money = DecimalField(max_digits=14, decimal_places=2)
    n = PaymentOccurrence.objects.exclude(user=F("commitment__user")).count()
    if n:
        problems.append(f"{n} payment date(s) belong to a different user than their commitment")
    n = PaymentConfirmation.objects.exclude(user=F("occurrence__user")).count()
    if n:
        problems.append(f"{n} confirmation(s) belong to a different user than their payment")
    n = Notification.objects.exclude(user=F("occurrence__user")).count()
    if n:
        problems.append(f"{n} notification(s) belong to a different user than their payment")
    paid = PaymentOccurrence.objects.annotate(
        paid=Coalesce(Sum("confirmations__amount", filter=Q(confirmations__is_reversed=False)),
                      Value(ZERO, output_field=money), output_field=money))
    n = paid.filter(expected_amount__isnull=False, paid__gt=F("expected_amount")).count()
    if n:
        problems.append(f"{n} payment date(s) have more confirmed than the amount due")
    n = paid.filter(expected_amount__isnull=True, paid__gt=0).count()
    if n:
        problems.append(f"{n} payment date(s) have confirmations but no known amount")
    for loan in Commitment.objects.filter(category=Category.LOAN_EMI, installment_count__isnull=False):
        live = loan.occurrences.filter(is_cancelled=False).count()
        if live > loan.installment_count:
            problems.append(f"Loan '{loan.title}' has {live} installments but its tenure is {loan.installment_count}")
    n = Profile.objects.filter(email_normalized__isnull=True, mobile__isnull=True).count()
    if n:
        problems.append(f"{n} profile(s) have neither email nor mobile")
    return problems
