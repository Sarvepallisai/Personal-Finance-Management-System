from datetime import date

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Sum
from django.shortcuts import render
from django.utils import timezone

from payments import scheduling
from payments import services as payment_services
from payments.loan_stats import loan_summary
from payments.models import ZERO, Category, Commitment, PaymentConfirmation
from payments.timetable import parse_month

from . import analytics

REPORT_VIEWS = ("summary", "history", "forecast", "loans")


def _month_nav(year, month):
    py, pm = scheduling.shift_month(year, month, -1)
    ny, nm = scheduling.shift_month(year, month, 1)
    return {"month_date": date(year, month, 1), "prev_month": f"{py:04d}-{pm:02d}", "next_month": f"{ny:04d}-{nm:02d}"}


@login_required
def dashboard(request):
    today = timezone.localdate()
    year, month = parse_month(request.GET.get("month"), today)
    last_day = scheduling.clamp_day(year, month, 31)
    payment_services.ensure_occurrences(
        request.user, through=max(last_day, scheduling.default_horizon(today)), today=today,
    )
    data = analytics.dashboard_data(request.user, year, month, today)
    attention = analytics.attention_items(request.user, today)
    now = timezone.now()
    popup = [o for o in attention if not (o.snoozed_until and o.snoozed_until > now)][:3]
    context = {
        "greeting": analytics.greeting(timezone.localtime().hour),
        "data": data,
        "attention": attention[:5],
        "attention_count": len(attention),
        "next_payment": analytics.next_payment(request.user, today),
        "popup_items": popup,
        "popup_ids": ",".join(str(o.pk) for o in popup),
        "is_current": (year, month) == (today.year, today.month),
    }
    context.update(_month_nav(year, month))
    return render(request, "reports/dashboard.html", context)


@login_required
def reports(request):
    today = timezone.localdate()
    view = request.GET.get("view")
    if view not in REPORT_VIEWS:
        view = "summary"
    year, month = parse_month(request.GET.get("month"), today)
    context = {"view": view, "is_current": (year, month) == (today.year, today.month)}
    context.update(_month_nav(year, month))
    if view == "summary":
        last_day = scheduling.clamp_day(year, month, 31)
        payment_services.ensure_occurrences(request.user, through=last_day, today=today)
        context["data"] = analytics.dashboard_data(request.user, year, month, today)
    elif view == "history":
        queryset = PaymentConfirmation.objects.filter(
            user=request.user, paid_on__year=year, paid_on__month=month,
        ).select_related("occurrence")
        context["total"] = queryset.filter(is_reversed=False).aggregate(t=Sum("amount"))["t"] or ZERO
        context["page"] = Paginator(queryset, 50).get_page(request.GET.get("page"))
    elif view == "forecast":
        try:
            months = int(request.GET.get("months", 6))
        except ValueError:
            months = 6
        months = months if months in (3, 6, 12) else 6
        rows = analytics.forecast(request.user, today, months)
        context.update({
            "rows": rows, "months": months,
            "grand_total": sum((r["total"] for r in rows), ZERO),
            "unknown_total": sum(r["unknown"] for r in rows),
        })
    else:
        loans = Commitment.objects.filter(user=request.user, category=Category.LOAN_EMI, is_active=True).order_by("title")
        context["loans"] = [(loan, loan_summary(loan, today)) for loan in loans]
    return render(request, "reports/reports.html", context)
