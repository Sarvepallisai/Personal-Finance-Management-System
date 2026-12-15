import uuid
from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods, require_POST

from . import scheduling, services
from .forms import BillAmountForm, CommitmentForm, ConfirmPaymentForm, SnoozeForm
from .models import Category, Commitment, PaymentConfirmation, PaymentOccurrence
from .status import decorate, needs_confirmation
from .timetable import build_timetable, parse_month


def _commitment_redirect(commitment):
    if commitment.is_loan:
        return redirect("loans:loan_detail", pk=commitment.pk)
    return redirect("payments:commitment_detail", pk=commitment.pk)


@login_required
def commitment_list(request):
    today = timezone.localdate()
    services.ensure_occurrences(request.user, today=today)
    category = request.GET.get("category", "")
    queryset = Commitment.objects.filter(user=request.user)
    if category in Category.values:
        queryset = queryset.filter(category=category)
    commitments = list(queryset.order_by("title", "id"))

    wanted = {c.pk for c in commitments if c.is_active}
    next_map = {}
    if wanted:
        upcoming = (
            PaymentOccurrence.objects.for_user(request.user)
            .filter(is_cancelled=False, due_date__gte=today, commitment_id__in=wanted)
            .with_paid().order_by("due_date", "id")
        )
        for occ in upcoming.iterator():
            if occ.commitment_id in next_map:
                continue
            decorate([occ], today)
            if occ.settlement_code in ("PAID", "NONE"):
                continue
            next_map[occ.commitment_id] = occ
            if len(next_map) == len(wanted):
                break
    for commitment in commitments:
        commitment.next_occurrence = next_map.get(commitment.pk)

    due = list(
        PaymentOccurrence.objects.for_user(request.user)
        .filter(is_cancelled=False, due_date__lte=today).with_paid().order_by("due_date", "id")
    )
    decorate(due, today)
    needs = [o for o in due if needs_confirmation(o)]
    return render(request, "payments/commitment_list.html", {
        "active": [c for c in commitments if c.is_active],
        "inactive": [c for c in commitments if not c.is_active],
        "needs": needs[:15],
        "needs_total": len(needs),
        "category": category,
        "categories": Category.choices,
    })


@login_required
@require_http_methods(["GET", "POST"])
def commitment_new(request):
    initial = {}
    chosen = request.GET.get("category")
    if chosen in Category.values:
        initial["category"] = chosen
    form = CommitmentForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        commitment = services.save_commitment(form, request.user)
        messages.success(request, _("Saved. Your payment schedule has been created."))
        return _commitment_redirect(commitment)
    return render(request, "payments/commitment_form.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
def commitment_edit(request, pk):
    commitment = get_object_or_404(Commitment, pk=pk, user=request.user)
    form = CommitmentForm(request.POST or None, instance=commitment)
    if request.method == "POST" and form.is_valid():
        services.save_commitment(form, request.user)
        messages.success(request, _("Changes saved for future payments."))
        return _commitment_redirect(commitment)
    return render(request, "payments/commitment_form.html", {"form": form, "commitment": commitment})


@login_required
def commitment_detail(request, pk):
    commitment = get_object_or_404(Commitment, pk=pk, user=request.user)
    if commitment.is_loan:
        return redirect("loans:loan_detail", pk=commitment.pk)
    today = timezone.localdate()
    services.ensure_occurrences(request.user, today=today)
    occurrences = list(commitment.occurrences.filter(is_cancelled=False).with_paid().order_by("due_date", "id"))
    decorate(occurrences, today)
    needs, upcoming, history = [], [], []
    for occ in occurrences:
        if needs_confirmation(occ):
            needs.append(occ)
        elif occ.settlement_code in ("PAID", "NONE"):
            history.append(occ)
        else:
            upcoming.append(occ)
    history.reverse()
    return render(request, "payments/commitment_detail.html", {
        "c": commitment, "needs": needs, "upcoming": upcoming, "history": history,
    })


@login_required
@require_POST
def commitment_deactivate(request, pk):
    commitment = services.deactivate_commitment(request.user, pk)
    messages.success(request, _("Deactivated. Future unconfirmed payments were cancelled; your history is kept."))
    return _commitment_redirect(commitment)


@login_required
@require_POST
def commitment_reactivate(request, pk):
    commitment = services.reactivate_commitment(request.user, pk)
    messages.success(request, _("Reactivated. Valid future payments are back on your schedule."))
    return _commitment_redirect(commitment)


# ------------------------------------------------------------ occurrences
def _load_occurrence(request, pk):
    return get_object_or_404(
        PaymentOccurrence.objects.for_user(request.user).with_paid().select_related("commitment"), pk=pk,
    )


def _occurrence_page(request, occ, confirm_form=None, bill_form=None):
    today = timezone.localdate()
    decorate([occ], today)
    if confirm_form is None:
        initial = {"paid_on": today, "submission_token": uuid.uuid4()}
        if occ.remaining:
            initial["amount"] = occ.remaining
        if occ.amount_type == "ESTIMATED":
            initial["bill_amount"] = occ.expected_amount
        confirm_form = ConfirmPaymentForm(occ, initial=initial)
    can_pay = not occ.is_cancelled and occ.settlement_code in ("UNPAID", "PARTIAL")
    return render(request, "payments/occurrence_detail.html", {
        "occ": occ,
        "today": today,
        "confirm_form": confirm_form,
        "bill_form": bill_form or BillAmountForm(),
        "snooze_form": SnoozeForm(),
        "confirmations": occ.confirmations.all(),
        "snoozed": services.is_snoozed(occ),
        "can_pay": can_pay,
        "can_edit_bill": not occ.is_cancelled and occ.amount_type != "FIXED",
    })


@login_required
def occurrence_detail(request, pk):
    return _occurrence_page(request, _load_occurrence(request, pk))


@login_required
@require_POST
def occurrence_confirm(request, pk):
    occ = _load_occurrence(request, pk)
    form = ConfirmPaymentForm(occ, request.POST)
    if form.is_valid():
        data = form.cleaned_data
        try:
            _confirmation, created = services.confirm_payment(
                request.user, occ.pk, amount=data["amount"], paid_on=data["paid_on"], note=data["note"],
                token=data["submission_token"], bill_amount=data.get("bill_amount"),
            )
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            if created:
                messages.success(request, _("Payment confirmed."))
            else:
                messages.info(request, _("This payment was already recorded."))
            return redirect("payments:occurrence_detail", pk=occ.pk)
    return _occurrence_page(request, _load_occurrence(request, pk), confirm_form=form)


@login_required
@require_POST
def occurrence_bill(request, pk):
    occ = _load_occurrence(request, pk)
    form = BillAmountForm(request.POST)
    if form.is_valid():
        try:
            services.set_actual_amount(request.user, occ.pk, form.cleaned_data["amount"])
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, _("Bill amount updated."))
            return redirect("payments:occurrence_detail", pk=occ.pk)
    return _occurrence_page(request, _load_occurrence(request, pk), bill_form=form)


@login_required
@require_POST
def occurrence_snooze(request, pk):
    occ = _load_occurrence(request, pk)
    form = SnoozeForm(request.POST)
    if form.is_valid():
        until = services.snooze_until_for(form.cleaned_data["when"])
        try:
            services.snooze_occurrence(request.user, occ.pk, until)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, _("Reminders paused. The due date has not changed."))
    return redirect("payments:occurrence_detail", pk=occ.pk)


@login_required
@require_POST
def confirmation_undo(request, pk):
    confirmation, changed = services.reverse_confirmation(request.user, pk)
    if changed:
        messages.success(request, _("The confirmation was undone. It stays in your history."))
    return redirect("payments:occurrence_detail", pk=confirmation.occurrence_id)


# --------------------------------------------------------------- schedule
@login_required
def schedule(request):
    today = timezone.localdate()
    year, month = parse_month(request.GET.get("month"), today)
    last_day = scheduling.clamp_day(year, month, 31)
    services.ensure_occurrences(request.user, through=last_day, today=today)
    data = build_timetable(request.user, year, month, today)
    prev_year, prev_month = scheduling.shift_month(year, month, -1)
    next_year, next_month = scheduling.shift_month(year, month, 1)
    return render(request, "payments/schedule.html", {
        "tt": data,
        "month_date": date(year, month, 1),
        "prev_month": f"{prev_year:04d}-{prev_month:02d}",
        "next_month": f"{next_year:04d}-{next_month:02d}",
        "is_current": (year, month) == (today.year, today.month),
    })
