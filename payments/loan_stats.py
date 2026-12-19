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
        "first_due_date": occurrences[0].due_date if occurrences else None,
        "last_due_date": occurrences[-1].due_date if occurrences else None,
    }
