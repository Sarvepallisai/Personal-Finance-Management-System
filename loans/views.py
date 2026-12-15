from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from payments import services
from payments.loan_stats import loan_summary
from payments.models import Category, Commitment


def _loan_or_404(request, pk):
    return get_object_or_404(Commitment, pk=pk, user=request.user, category=Category.LOAN_EMI)


@login_required
def loan_list(request):
    today = timezone.localdate()
    loans = Commitment.objects.filter(user=request.user, category=Category.LOAN_EMI).order_by("-is_active", "title")
    items = [(loan, loan_summary(loan, today)) for loan in loans]
    return render(request, "loans/loan_list.html", {
        "active": [i for i in items if i[0].is_active],
        "inactive": [i for i in items if not i[0].is_active],
    })


@login_required
def loan_detail(request, pk):
    loan = _loan_or_404(request, pk)
    summary = loan_summary(loan, timezone.localdate())
    return render(request, "loans/loan_detail.html", {"loan": loan, "s": summary})


@login_required
@require_POST
def loan_confirm_earlier(request, pk):
    loan = _loan_or_404(request, pk)
    if request.POST.get("agree") != "on":
        messages.error(request, _("Please tick the box to confirm that you paid these installments."))
    else:
        count = services.confirm_earlier_installments(request.user, loan.pk)
        messages.success(request, _("%(count)s earlier installments were marked as paid.") % {"count": count})
    return redirect("loans:loan_detail", pk=loan.pk)
