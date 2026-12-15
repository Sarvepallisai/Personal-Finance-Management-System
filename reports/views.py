from django.contrib.auth.decorators import login_required
from django.shortcuts import render


@login_required
def dashboard(request):
    # TEMPORARY STUB (Step 2). The real dashboard replaces this in a later step.
    return render(request, "reports/dashboard_stub.html")
