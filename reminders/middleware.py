import logging
import time

from . import services

logger = logging.getLogger(__name__)
INTERVAL_SECONDS = 300
SKIP_PREFIXES = ("/static/", "/admin/", "/i18n/")


class LazyReminderMiddleware:
    # Without a scheduler, reminders are created when a signed-in user opens a page
    # (at most once every 5 minutes per session).
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (
            user is not None and user.is_authenticated and request.method == "GET"
            and not request.path.startswith(SKIP_PREFIXES)
        ):
            last = request.session.get("pfms_reminders_at", 0)
            if time.time() - last > INTERVAL_SECONDS:
                request.session["pfms_reminders_at"] = time.time()
                try:
                    services.process_user(user, source="LOGIN")
                except Exception:
                    logger.exception("Automatic reminder processing failed")
        return self.get_response(request)
