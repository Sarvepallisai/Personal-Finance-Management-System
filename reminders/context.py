from django.db.models import F, Q

from payments.models import PaymentOccurrence

from .models import Notification


def actionable_occurrences(user):
    return (PaymentOccurrence.objects.for_user(user).active().with_paid()
            .filter(Q(expected_amount__isnull=True) | Q(expected_amount__gt=F("paid_total")))
            .order_by().values("pk"))


def bell(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    queryset = Notification.objects.filter(user=user, channel="IN_APP", occurrence_id__in=actionable_occurrences(user))
    return {
        "pf_unread": queryset.filter(read_at__isnull=True).count(),
        "pf_recent": list(queryset[:5]),
    }
