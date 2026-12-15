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
