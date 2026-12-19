from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie


@never_cache
@ensure_csrf_cookie
def csrf_failure(request, reason=""):
    # Do not expose internal failure details or accept an invalid submission.
    return render(request, "accounts/form_expired.html", status=403)
