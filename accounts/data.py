"""Account data services: export, sample-data clean-up, full clear and account deletion."""
import json

from django.db import transaction
from django.utils import timezone

from payments.models import Commitment, PaymentConfirmation, PaymentOccurrence
from reminders.models import Notification, ReminderSetting


def _text(value):
    return None if value is None else str(value)


def export_user_data(user):
    profile = getattr(user, "profile", None)
    confirmations = {}
    for c in PaymentConfirmation.objects.filter(user=user).order_by("created_at", "id"):
        confirmations.setdefault(c.occurrence_id, []).append({
            "amount": _text(c.amount), "paid_on": c.paid_on.isoformat(), "note": c.note,
            "undone": c.is_reversed, "recorded_at": c.created_at.isoformat(),
        })
    payments = [{
        "commitment_id": o.commitment_id, "title": o.title_snapshot, "category": o.category_snapshot,
        "due_date": o.due_date.isoformat(), "installment_no": o.sequence_number,
        "amount_due": _text(o.expected_amount), "amount_type": o.amount_type,
        "original_estimate": _text(o.original_estimate), "payment_method": o.payment_method_snapshot,
        "cancelled": o.is_cancelled, "confirmations": confirmations.get(o.pk, []),
    } for o in PaymentOccurrence.objects.filter(user=user).order_by("due_date", "id")]
    return {
        "app": "PFMS", "format_version": 1, "exported_at": timezone.now().isoformat(),
        "account": {
            "name": user.first_name, "email": profile.email_normalized if profile else None,
            "mobile": profile.mobile if profile else None, "language": profile.language if profile else None,
        },
        "commitments": [{
            "id": c.pk, "title": c.title, "category": c.category, "frequency": c.frequency,
            "amount_type": c.amount_type, "amount": _text(c.amount), "start_date": c.start_date.isoformat(),
            "due_day": c.due_day, "installment_count": c.installment_count,
            "end_date": c.end_date.isoformat() if c.end_date else None,
            "payment_method_nickname": c.payment_method_nickname, "notes": c.notes, "active": c.is_active,
        } for c in Commitment.objects.filter(user=user).order_by("id")],
        "payments": payments,
        "reminder_rules": [{
            "commitment_id": r.commitment_id, "days_before": r.days_before, "on_due_day": r.remind_on_due_day,
            "after_due_first_day": r.overdue_first_day, "after_due_repeat_days": r.overdue_repeat_days,
            "in_app": r.in_app, "email": r.email, "sms": r.sms,
        } for r in ReminderSetting.objects.filter(user=user)],
        "notifications": [{
            "title": n.title, "message": n.message, "channel": n.channel, "created_at": n.created_at.isoformat(),
            "read": n.read_at is not None,
        } for n in Notification.objects.filter(user=user).order_by("created_at", "id")],
    }


def export_json_bytes(user):
    return json.dumps(export_user_data(user), ensure_ascii=False, indent=2).encode("utf-8")


@transaction.atomic
def purge_payment_data(user, only_sample=False):
    # Foreign keys are PROTECT on purpose, so history is removed in dependency order and only here.
    commitments = Commitment.objects.filter(user=user)
    if only_sample:
        commitments = commitments.filter(is_sample=True)
    occurrences = PaymentOccurrence.objects.filter(user=user, commitment__in=commitments)
    Notification.objects.filter(user=user, occurrence__in=occurrences).delete()
    PaymentConfirmation.objects.filter(user=user, occurrence__in=occurrences).delete()
    count = commitments.count()
    ReminderSetting.objects.filter(user=user, commitment__in=commitments).delete()
    occurrences.delete()
    commitments.delete()
    return count


@transaction.atomic
def delete_account(user):
    purge_payment_data(user)
    user.delete()  # profile and reminder rules cascade
