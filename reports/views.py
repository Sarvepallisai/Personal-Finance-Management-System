from datetime import date, timedelta

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Sum
from django.http import Http404
from django.shortcuts import render
from django.utils.translation import gettext as _
from django.utils import timezone

from payments import scheduling
from payments import services as payment_services
from payments.loan_stats import loan_summary
from payments.models import ZERO, Category, Commitment, PaymentConfirmation
from payments.timetable import build_timetable, parse_month_request, picker_context

from . import analytics
from .exports import csv_response

REPORT_VIEWS = ("summary", "history", "forecast", "loans")


def _month_nav(year, month, today=None):
    py, pm = scheduling.shift_month(year, month, -1)
    ny, nm = scheduling.shift_month(year, month, 1)
    context = {"month_date": date(year, month, 1), "prev_month": f"{py:04d}-{pm:02d}", "next_month": f"{ny:04d}-{nm:02d}"}
    context.update(picker_context(year, month, today or timezone.localdate()))
    return context


@login_required
def dashboard(request):
    today = timezone.localdate()
    year, month = parse_month_request(request.GET, today)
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
        "ins": analytics.insights(request.user, today, data, attention),
        "attention": attention[:5],
        "attention_count": len(attention),
        "next_payment": analytics.next_payment(request.user, today),
        "popup_items": popup,
        "popup_ids": ",".join(str(o.pk) for o in popup),
        "is_current": (year, month) == (today.year, today.month),
    }
    context.update(_month_nav(year, month, today))
    return render(request, "reports/dashboard.html", context)


@login_required
def reports(request):
    today = timezone.localdate()
    view = request.GET.get("view")
    if view not in REPORT_VIEWS:
        view = "summary"
    year, month = parse_month_request(request.GET, today)
    context = {"view": view, "is_current": (year, month) == (today.year, today.month)}
    context.update(_month_nav(year, month, today))
    if view == "summary":
        last_day = scheduling.clamp_day(year, month, 31)
        payment_services.ensure_occurrences(
            request.user, through=max(last_day, today + timedelta(days=31)), today=today)
        context["data"] = analytics.dashboard_data(request.user, year, month, today)
        context["ins"] = analytics.insights(request.user, today, context["data"])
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
        running = ZERO
        for row in rows:
            running += row["total"]
            row["cumulative"] = running
        context.update({
            "rows": rows, "months": months,
            "grand_total": sum((r["total"] for r in rows), ZERO),
            "unknown_total": sum(r["unknown"] for r in rows),
        })
    else:
        loans = Commitment.objects.filter(user=request.user, category=Category.LOAN_EMI, is_active=True).order_by("title")
        context["loans"] = [(loan, loan_summary(loan, today)) for loan in loans]
    return render(request, "reports/reports.html", context)


def _plan_rows(user, year, month, today):
    payment_services.ensure_occurrences(user, through=scheduling.clamp_day(year, month, 31), today=today)
    return build_timetable(user, year, month, today)


@login_required
def print_plan(request):
    today = timezone.localdate()
    year, month = parse_month_request(request.GET, today)
    tt = _plan_rows(request.user, year, month, today)
    return render(request, "reports/print_plan.html", {
        "tt": tt, "month_date": date(year, month, 1), "printed_on": timezone.localtime(),
    })


@login_required
def export_csv(request, kind):
    today = timezone.localdate()
    year, month = parse_month_request(request.GET, today)
    stamp = f"{year:04d}-{month:02d}"
    if kind == "payments":
        tt = _plan_rows(request.user, year, month, today)
        rows = []
        for group in tt["groups"]:
            for o in group["items"]:
                rows.append([
                    o.due_date.isoformat(), o.title_snapshot, o.get_category_snapshot_display(), o.sequence_number,
                    o.status.label, o.expected_amount, o.get_amount_type_display(), o.paid_amount, o.remaining,
                    group["cumulative"], group["cumulative_remaining"],
                ])
        header = [_("Due date"), _("Payment"), _("Type"), _("Installment no."), _("Status"), _("Amount due"),
                  _("Amount type"), _("Confirmed paid"), _("Remaining"), _("Needed by date"),
                  _("Still to arrange by this date")]
        return csv_response(f"pfms-payments-{stamp}.csv", header, rows)
    if kind == "confirmations":
        queryset = PaymentConfirmation.objects.filter(
            user=request.user, paid_on__year=year, paid_on__month=month).select_related("occurrence")
        rows = [[c.paid_on.isoformat(), c.occurrence.title_snapshot, c.occurrence.due_date.isoformat(), c.amount,
                 c.note, c.is_reversed] for c in queryset]
        header = [_("Date paid"), _("Payment"), _("Due date"), _("Amount"), _("Note"), _("Undone")]
        return csv_response(f"pfms-confirmed-{stamp}.csv", header, rows)
    if kind == "commitments":
        rows = [[c.title, c.get_category_display(), c.get_frequency_display(), c.get_amount_type_display(), c.amount,
                 c.start_date.isoformat(), c.due_day, c.installment_count,
                 c.end_date.isoformat() if c.end_date else "", c.payment_method_nickname, c.is_active]
                for c in Commitment.objects.filter(user=request.user).order_by("title", "id")]
        header = [_("Name"), _("Type"), _("How often"), _("Amount type"), _("Amount"), _("First payment date"),
                  _("Due day of the month"), _("Number of payments"), _("Last payment date"),
                  _("Payment method nickname"), _("Active")]
        return csv_response("pfms-payments-list.csv", header, rows)
    if kind == "forecast":
        months = request.GET.get("months")
        months = int(months) if months in ("3", "6", "12") else 6
        rows = [[r["key"], r["fixed"], r["estimated"], r["total"], r["unknown"], r["paid"]]
                for r in analytics.forecast(request.user, today, months)]
        header = [_("Month"), _("Fixed or actual amount"), _("Estimated amount"), _("Total expected"),
                  _("Bills with amount to be confirmed"), _("Confirmed paid")]
        return csv_response(f"pfms-forecast-{months}m.csv", header, rows)
    raise Http404
