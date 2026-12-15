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
