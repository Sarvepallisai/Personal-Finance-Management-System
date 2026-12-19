import math
from datetime import date, timedelta
from decimal import Decimal

from django.utils.formats import date_format
from django.utils.translation import gettext as _

from core.formatting import format_inr
from core.templatetags.pf_extras import CATEGORY_ICONS
from payments import scheduling
from payments import services as payment_services
from payments.models import ZERO, Category, PaymentOccurrence
from payments.status import decorate, needs_confirmation
from payments.timetable import build_timetable

# (segment colour, text colour on that segment): muted greens, ambers and greys.
CATEGORY_STYLE = {
    "LOAN_EMI": ("#3F7D58", "#FFFFFF"),
    "CREDIT_CARD": ("#D9A441", "#202624"),
    "RENT": ("#94A3B8", "#202624"),
    "UTILITY": ("#8FBF9F", "#202624"),
    "OTHER": ("#E3C88A", "#202624"),
}


def greeting(hour):
    if hour < 12:
        return _("Good morning")
    if hour < 17:
        return _("Good afternoon")
    if hour < 21:
        return _("Good evening")
    return _("Good night")


def nice_axis(max_value, ticks=4):
    # Returns (axis_max, step): 4 equal steps with round labels such as 2K, 4K, 6K, 8K.
    value = float(max_value)
    if value <= 0:
        return 4000.0, 1000.0
    raw = value / ticks
    magnitude = 10 ** math.floor(math.log10(raw))
    step = magnitude
    for factor in (1, 2, 2.5, 5, 10):
        step = factor * magnitude
        if step * ticks >= value:
            break
    return step * ticks, step


def allocate_percentages(values):
    # Whole-number percentages that add up to exactly 100 (largest remainder method).
    values = [Decimal(v) for v in values]
    total = sum(values, ZERO)
    if total <= 0:
        return [0] * len(values)
    raw = [v * 100 / total for v in values]
    base = [int(r) for r in raw]
    order = sorted(range(len(values)), key=lambda i: raw[i] - base[i], reverse=True)
    for i in order[: 100 - sum(base)]:
        base[i] += 1
    return base


def dashboard_data(user, year, month, today):
    tt = build_timetable(user, year, month, today)
    days = []
    for group in tt["groups"]:
        paid = needs = upcoming = ZERO
        for occ in group["items"]:
            if occ.expected_amount is None or occ.settlement_code == "NONE":
                occ.buckets = "always"
                continue
            buckets = []
            if occ.paid_amount > 0:
                paid += occ.paid_amount
                buckets.append("paid")
            if occ.remaining and occ.remaining > 0:
                if needs_confirmation(occ):
                    needs += occ.remaining
                    buckets.append("needs")
                else:
                    upcoming += occ.remaining
                    buckets.append("upcoming")
            occ.buckets = " ".join(buckets) or "paid"
        days.append({
            "date": group["date"].isoformat(), "label": date_format(group["date"], "j M"),
            "paid": float(paid), "needs": float(needs), "upcoming": float(upcoming),
            "total": float(paid + needs + upcoming), "unknown": group["unknown_count"],
        })
    axis_max, step = nice_axis(max((d["total"] for d in days), default=0))

    totals = {}
    for group in tt["groups"]:
        for occ in group["items"]:
            if not occ.expected_amount:
                continue
            row = totals.setdefault(occ.category_snapshot, [ZERO, ZERO])
            row[0] += occ.expected_amount
            row[1] += occ.paid_amount
    ordered = sorted(totals.items(), key=lambda item: item[1][0], reverse=True)
    amounts = [row[0] for _key, row in ordered]
    percents = allocate_percentages(amounts)
    total = sum(amounts, ZERO)
    names = dict(Category.choices)
    categories = []
    for (key, (amount, paid)), percent in zip(ordered, percents):
        color, text = CATEGORY_STYLE[key]
        categories.append({
            "key": key, "name": str(names[key]), "icon": CATEGORY_ICONS.get(key, "wallet2"),
            "amount": amount, "paid": paid, "percent": percent,
            "paid_percent": min(int(paid * 100 / amount), 100),
            "share": float(amount / total), "color": color, "text": text,
        })
    chart = {
        "axisMax": axis_max, "step": step, "days": days,
        "labels": {"paid": _("Paid"), "needs": _("Needs confirmation"), "upcoming": _("Upcoming"),
                   "total": _("Total payments")},
        "categories": [
            {"name": c["name"], "amount": float(c["amount"]), "percent": c["percent"], "share": c["share"],
             "color": c["color"], "text": c["text"]} for c in categories
        ],
        "total": float(total), "totalLabel": format_inr(total),
    }
    return {"tt": tt, "chart": chart, "categories": categories, "total": total}


def attention_items(user, today):
    rows = list(
        PaymentOccurrence.objects.for_user(user).filter(is_cancelled=False, due_date__lte=today)
        .with_paid().select_related("commitment").order_by("due_date", "id")
    )
    decorate(rows, today)
    return [o for o in rows if needs_confirmation(o)]


def next_payment(user, today):
    rows = (
        PaymentOccurrence.objects.for_user(user).filter(is_cancelled=False, due_date__gte=today)
        .with_paid().order_by("due_date", "id")
    )
    for occ in rows.iterator():
        decorate([occ], today)
        if occ.settlement_code not in ("PAID", "NONE"):
            return occ
    return None


def forecast(user, today, months=6):
    months = months if months in (3, 6, 12) else 6
    end_year, end_month = scheduling.shift_month(today.year, today.month, months - 1)
    end = scheduling.clamp_day(end_year, end_month, 31)
    payment_services.ensure_occurrences(user, through=end, today=today)
    rows = {}
    for i in range(months):
        y, m = scheduling.shift_month(today.year, today.month, i)
        rows[(y, m)] = {"month": date(y, m, 1), "key": f"{y:04d}-{m:02d}", "fixed": ZERO,
                        "estimated": ZERO, "unknown": 0, "paid": ZERO}
    queryset = (
        PaymentOccurrence.objects.for_user(user)
        .filter(is_cancelled=False, due_date__range=(date(today.year, today.month, 1), end)).with_paid()
    )
    for occ in queryset:
        row = rows[(occ.due_date.year, occ.due_date.month)]
        if occ.expected_amount is None:
            row["unknown"] += 1
        elif occ.amount_type == "ESTIMATED":
            row["estimated"] += occ.expected_amount
        else:
            row["fixed"] += occ.expected_amount
        row["paid"] += occ.paid_total
    result = list(rows.values())
    for row in result:
        row["total"] = row["fixed"] + row["estimated"]
    return result


def insights(user, today, data, attention=None):
    # Plain facts from your own entries. Nothing is guessed or predicted.
    tt = data["tt"]
    rows = list(
        PaymentOccurrence.objects.for_user(user)
        .filter(is_cancelled=False, due_date__range=(today, today + timedelta(days=29))).with_paid()
    )
    decorate(rows, today)
    open_rows = [o for o in rows if o.settlement_code in ("UNPAID", "PARTIAL")]
    known = [o for o in open_rows if o.remaining is not None]
    attention = attention if attention is not None else attention_items(user, today)
    month_items = [o for g in tt["groups"] for o in g["items"] if o.expected_amount]
    busiest = max(tt["groups"], key=lambda g: g["scheduled"], default=None)
    largest = max(month_items, key=lambda o: o.expected_amount, default=None)
    scheduled = tt["totals"]["scheduled"]
    return {
        "next7": sum((o.remaining for o in known if o.due_date <= today + timedelta(days=6)), ZERO),
        "next30": sum((o.remaining for o in known), ZERO),
        "unknown30": sum(1 for o in open_rows if o.expected_amount is None),
        "overdue_total": sum((o.remaining for o in attention if o.remaining is not None), ZERO),
        "overdue_count": len(attention),
        "busiest": busiest if busiest and busiest["scheduled"] > 0 else None,
        "largest": largest,
        "top_category": data["categories"][0] if data["categories"] else None,
        "paid_percent": int(tt["totals"]["paid"] * 100 / scheduled) if scheduled > 0 else None,
        "has_any": bool(known or attention or month_items),
    }
