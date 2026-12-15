from .models import Notification


def bell(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    queryset = Notification.objects.filter(user=user, channel="IN_APP")
    return {
        "pf_unread": queryset.filter(read_at__isnull=True).count(),
        "pf_recent": list(queryset[:5]),
    }
