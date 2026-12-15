import uuid
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from core.formatting import format_inr

from . import scheduling, services
from .forms import CommitmentForm
from .models import Commitment, PaymentConfirmation, PaymentOccurrence
from .status import status_for
from .testutils import TODAY, make_commitment, make_user
from .timetable import build_timetable


def d(y, m, day):
    return date(y, m, day)


def fresh(pk):
    return PaymentOccurrence.objects.with_paid().get(pk=pk)


class SchedulingTests(SimpleTestCase):
    def dates(self, **kw):
        args = dict(frequency="MONTHLY", start_date=d(2025, 1, 31), due_day=31, installment_count=None, end_date=None)
        args.update(kw)
        through = args.pop("through", d(2025, 12, 31))
        return [due for _seq, due in scheduling.schedule_for(
            args["frequency"], args["start_date"], args["due_day"], args["installment_count"], args["end_date"], through)]

    def test_month_end_clamps_and_does_not_drift(self):
        self.assertEqual(self.dates(through=d(2025, 5, 31)),
                         [d(2025, 1, 31), d(2025, 2, 28), d(2025, 3, 31), d(2025, 4, 30), d(2025, 5, 31)])

    def test_leap_year_february(self):
        self.assertEqual(self.dates(start_date=d(2024, 1, 29), due_day=29, through=d(2024, 3, 31)),
                         [d(2024, 1, 29), d(2024, 2, 29), d(2024, 3, 29)])
        self.assertEqual(self.dates(start_date=d(2025, 1, 29), due_day=29, through=d(2025, 3, 31))[1], d(2025, 2, 28))

    def test_yearly_on_leap_day(self):
        dates = self.dates(frequency="YEARLY", start_date=d(2024, 2, 29), due_day=29, through=d(2028, 12, 31))
        self.assertEqual(dates, [d(2024, 2, 29), d(2025, 2, 28), d(2026, 2, 28), d(2027, 2, 28), d(2028, 2, 29)])

    def test_quarterly(self):
        self.assertEqual(self.dates(frequency="QUARTERLY", through=d(2025, 12, 31)),
                         [d(2025, 1, 31), d(2025, 4, 30), d(2025, 7, 31), d(2025, 10, 31)])

    def test_first_due_date_rules(self):
        self.assertEqual(scheduling.first_due_date(d(2025, 1, 20), 5), d(2025, 2, 5))
        self.assertEqual(scheduling.first_due_date(d(2025, 1, 5), 5), d(2025, 1, 5))
        self.assertEqual(scheduling.first_due_date(d(2025, 1, 6), 5), d(2025, 2, 5))
        self.assertEqual(scheduling.first_due_date(d(2025, 2, 15), 31), d(2025, 2, 28))

    def test_loan_tenure_is_exact(self):
        rows = scheduling.schedule_for("MONTHLY", d(2025, 1, 10), 10, 12, None, d(2025, 1, 1))
        self.assertEqual(len(rows), 12)
        self.assertEqual([s for s, _ in rows], list(range(1, 13)))
        self.assertEqual(rows[-1][1], d(2025, 12, 10))

    def test_end_date_is_respected(self):
        self.assertEqual(self.dates(start_date=d(2025, 1, 10), due_day=10, end_date=d(2025, 3, 10)),
                         [d(2025, 1, 10), d(2025, 2, 10), d(2025, 3, 10)])

    def test_one_time_ignores_horizon(self):
        rows = scheduling.schedule_for("ONE_TIME", d(2030, 5, 1), None, None, None, d(2025, 1, 1))
        self.assertEqual(rows, [(1, d(2030, 5, 1))])

    def test_two_years_match_clamped_days(self):
        rows = scheduling.schedule_for("MONTHLY", d(2025, 1, 31), 31, 24, None, TODAY)
        for _seq, due in rows:
            self.assertEqual(due.day, min(31, scheduling.clamp_day(due.year, due.month, 31).day))


class FormattingTests(SimpleTestCase):
    def test_indian_grouping(self):
        self.assertEqual(format_inr(Decimal("1234567.5")), "₹12,34,567.50")
        self.assertEqual(format_inr(Decimal("999")), "₹999")
        self.assertEqual(format_inr(Decimal("1000")), "₹1,000")
        self.assertEqual(format_inr(Decimal("0")), "₹0")
        self.assertEqual(format_inr(None), "—")


class ScheduleServiceTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")

    def test_loan_creates_every_installment_once(self):
        loan = make_commitment(self.user, category="LOAN_EMI", title="Car loan", amount=Decimal("5000"),
                               start_date=d(2025, 1, 31), due_day=31, installment_count=6)
        expected = [d(2025, 1, 31), d(2025, 2, 28), d(2025, 3, 31), d(2025, 4, 30), d(2025, 5, 31), d(2025, 6, 30)]
        self.assertEqual(list(loan.occurrences.values_list("due_date", flat=True)), expected)
        self.assertEqual(list(loan.occurrences.values_list("sequence_number", flat=True)), [1, 2, 3, 4, 5, 6])
        services.sync_occurrences(loan, today=TODAY, include_past=True)
        self.assertEqual(loan.occurrences.count(), 6)

    def test_open_ended_horizon_and_extension_without_duplicates(self):
        rent = make_commitment(self.user)
        self.assertEqual(rent.occurrences.count(), 13)
        self.assertEqual(rent.occurrences.last().due_date, d(2026, 6, 5))
        services.extend_schedule(rent, d(2027, 1, 31), today=TODAY)
        self.assertEqual(rent.occurrences.count(), 20)
        services.extend_schedule(rent, d(2027, 1, 31), today=TODAY)
        self.assertEqual(rent.occurrences.count(), 20)

    def test_old_open_ended_start_does_not_create_years_of_history(self):
        rent = make_commitment(self.user, start_date=d(2023, 1, 5))
        self.assertEqual(rent.occurrences.first().due_date, d(2025, 5, 5))

    def test_unknown_amount_is_null_and_not_in_totals(self):
        make_commitment(self.user, title="Card", category="CREDIT_CARD", amount_type="UNKNOWN", amount=None,
                        start_date=d(2025, 7, 10), due_day=10)
        occ = PaymentOccurrence.objects.get(due_date=d(2025, 7, 10))
        self.assertIsNone(occ.expected_amount)
        tt = build_timetable(self.user, 2025, 7, TODAY)
        self.assertEqual(tt["totals"]["scheduled"], Decimal("0"))
        self.assertEqual(tt["totals"]["unknown_count"], 1)

    def test_zero_value_bill_needs_no_payment(self):
        make_commitment(self.user, amount=Decimal("0"), start_date=d(2025, 7, 5))
        occ = fresh(PaymentOccurrence.objects.get(due_date=d(2025, 7, 5)).pk)
        self.assertEqual(status_for(occ, TODAY).key, "no_payment_due")
        with self.assertRaises(ValidationError):
            services.confirm_payment(self.user, occ.pk, Decimal("10"), TODAY, today=TODAY)

    def test_edit_updates_only_future_unconfirmed_and_keeps_snapshots(self):
        rent = make_commitment(self.user)
        july = rent.occurrences.get(due_date=d(2025, 7, 5))
        services.confirm_payment(self.user, july.pk, Decimal("1000"), d(2025, 6, 14), today=TODAY)
        rent.title, rent.amount = "Home Rent", Decimal("12000")
        rent.save()
        services.sync_occurrences(rent, today=TODAY)
        june = rent.occurrences.get(due_date=d(2025, 6, 5))
        july.refresh_from_db()
        august = rent.occurrences.get(due_date=d(2025, 8, 5))
        self.assertEqual((june.title_snapshot, june.expected_amount), ("Rent", Decimal("10000")))
        self.assertEqual((july.title_snapshot, july.expected_amount), ("Rent", Decimal("10000")))
        self.assertEqual((august.title_snapshot, august.expected_amount), ("Home Rent", Decimal("12000")))

    def test_deactivate_and_reactivate_respect_history_and_tenure(self):
        loan = make_commitment(self.user, category="LOAN_EMI", title="Loan", amount=Decimal("5000"),
                               start_date=d(2025, 5, 10), due_day=10, installment_count=6)
        july = loan.occurrences.get(due_date=d(2025, 7, 10))
        services.confirm_payment(self.user, july.pk, Decimal("1000"), d(2025, 6, 14), today=TODAY)
        services.deactivate_commitment(self.user, loan.pk, today=TODAY)
        cancelled = set(loan.occurrences.filter(is_cancelled=True).values_list("due_date", flat=True))
        self.assertEqual(cancelled, {d(2025, 8, 10), d(2025, 9, 10), d(2025, 10, 10)})
        loan.refresh_from_db()
        loan.installment_count = 5
        loan.save()
        services.reactivate_commitment(self.user, loan.pk, today=TODAY)
        cancelled = set(loan.occurrences.filter(is_cancelled=True).values_list("due_date", flat=True))
        self.assertEqual(cancelled, {d(2025, 10, 10)})
        self.assertEqual(loan.occurrences.count(), 6)


class ConfirmationTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")
        self.rent = make_commitment(self.user)
        self.occ = self.rent.occurrences.get(due_date=d(2025, 6, 5))

    def pay(self, amount, **kw):
        return services.confirm_payment(self.user, self.occ.pk, Decimal(amount), kw.pop("paid_on", TODAY),
                                        today=TODAY, **kw)

    def test_partial_full_and_reversal(self):
        first, _ = self.pay("4000")
        status = status_for(fresh(self.occ.pk), TODAY)
        self.assertEqual((status.key, status.needs_attention), ("partial", True))
        with self.assertRaises(ValidationError):
            self.pay("7000")
        second, _ = self.pay("6000")
        self.assertEqual(status_for(fresh(self.occ.pk), TODAY).key, "paid")
        services.reverse_confirmation(self.user, second.pk)
        occ = fresh(self.occ.pk)
        self.assertEqual(occ.paid_total, Decimal("4000"))
        self.assertEqual(status_for(occ, TODAY).key, "partial")
        _conf, changed = services.reverse_confirmation(self.user, second.pk)
        self.assertFalse(changed)
        self.assertEqual(fresh(self.occ.pk).paid_total, Decimal("4000"))
        self.assertEqual(PaymentConfirmation.objects.filter(occurrence=self.occ).count(), 2)

    def test_repeated_token_creates_one_confirmation(self):
        token = uuid.uuid4()
        first, created_first = self.pay("500", token=token)
        again, created_again = self.pay("500", token=token)
        self.assertTrue(created_first)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(PaymentConfirmation.objects.count(), 1)

    def test_token_cannot_be_reused_by_another_user(self):
        token = uuid.uuid4()
        self.pay("500", token=token)
        other = make_user("b@example.com")
        other_occ = make_commitment(other).occurrences.get(due_date=d(2025, 6, 5))
        with self.assertRaises(ValidationError):
            services.confirm_payment(other, other_occ.pk, Decimal("100"), TODAY, token=token, today=TODAY)

    def test_future_date_and_extra_decimals_rejected(self):
        with self.assertRaises(ValidationError):
            self.pay("100", paid_on=TODAY + timedelta(days=1))
        with self.assertRaises(ValidationError):
            self.pay("10.005")
        with self.assertRaises(ValidationError):
            self.pay("0")

    def test_estimated_bill_becomes_actual_and_keeps_estimate(self):
        make_commitment(self.user, title="Power", category="UTILITY", amount_type="ESTIMATED", amount=Decimal("1000"))
        occ = PaymentOccurrence.objects.get(title_snapshot="Power", due_date=d(2025, 6, 5))
        services.confirm_payment(self.user, occ.pk, Decimal("1300"), TODAY, bill_amount=Decimal("1300"), today=TODAY)
        occ = fresh(occ.pk)
        self.assertEqual((occ.expected_amount, occ.original_estimate, occ.amount_type),
                         (Decimal("1300"), Decimal("1000"), "ACTUAL"))
        self.assertEqual(status_for(occ, TODAY).key, "paid")

    def test_unknown_amount_needs_bill_amount(self):
        make_commitment(self.user, title="Card", category="CREDIT_CARD", amount_type="UNKNOWN", amount=None)
        occ = PaymentOccurrence.objects.get(title_snapshot="Card", due_date=d(2025, 6, 5))
        with self.assertRaises(ValidationError):
            services.confirm_payment(self.user, occ.pk, Decimal("100"), TODAY, today=TODAY)
        services.confirm_payment(self.user, occ.pk, Decimal("1000"), TODAY, bill_amount=Decimal("2500"), today=TODAY)
        occ = fresh(occ.pk)
        self.assertEqual((occ.expected_amount, occ.amount_type, occ.original_estimate), (Decimal("2500"), "ACTUAL", None))
        self.assertEqual(status_for(occ, TODAY).key, "partial")
        with self.assertRaises(ValidationError):
            services.set_actual_amount(self.user, occ.pk, Decimal("500"))

    def test_zero_bill_can_be_recorded_for_unknown_amount(self):
        make_commitment(self.user, title="Card", category="CREDIT_CARD", amount_type="UNKNOWN", amount=None)
        occ = PaymentOccurrence.objects.get(title_snapshot="Card", due_date=d(2025, 6, 5))
        services.set_actual_amount(self.user, occ.pk, Decimal("0"))
        self.assertEqual(status_for(fresh(occ.pk), TODAY).key, "no_payment_due")

    def test_fixed_amount_cannot_be_changed(self):
        with self.assertRaises(ValidationError):
            services.set_actual_amount(self.user, self.occ.pk, Decimal("5"))

    def test_other_user_cannot_touch_records(self):
        other = make_user("b@example.com")
        confirmation, _ = self.pay("100")
        with self.assertRaises(Http404):
            services.confirm_payment(other, self.occ.pk, Decimal("100"), TODAY, today=TODAY)
        with self.assertRaises(Http404):
            services.reverse_confirmation(other, confirmation.pk)
        with self.assertRaises(Http404):
            services.deactivate_commitment(other, self.rent.pk)

    def test_confirm_earlier_installments(self):
        loan = make_commitment(self.user, category="LOAN_EMI", title="Loan", amount=Decimal("5000"),
                               start_date=d(2025, 3, 10), due_day=10, installment_count=6)
        count = services.confirm_earlier_installments(self.user, loan.pk, today=TODAY)
        self.assertEqual(count, 4)  # Mar, Apr, May, Jun 10
        self.assertEqual(services.confirm_earlier_installments(self.user, loan.pk, today=TODAY), 0)


class SnoozeTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")
        self.occ = make_commitment(self.user).occurrences.get(due_date=d(2025, 6, 5))

    def test_snooze_never_changes_due_date_and_expires(self):
        now = timezone.now()
        until = services.snooze_until_for("3h", now)
        services.snooze_occurrence(self.user, self.occ.pk, until, now=now)
        self.occ.refresh_from_db()
        self.assertEqual(self.occ.due_date, d(2025, 6, 5))
        self.assertTrue(timezone.is_aware(self.occ.snoozed_until))
        self.assertTrue(services.is_snoozed(self.occ, now))
        self.assertFalse(services.is_snoozed(self.occ, until + timedelta(seconds=1)))

    def test_tomorrow_choice_is_nine_am_local(self):
        until = timezone.localtime(services.snooze_until_for("tomorrow"))
        self.assertEqual((until.hour, until.minute), (9, 0))
        self.assertEqual(until.date(), timezone.localdate() + timedelta(days=1))

    def test_invalid_snooze_times_rejected(self):
        now = timezone.now()
        with self.assertRaises(ValidationError):
            services.snooze_occurrence(self.user, self.occ.pk, now - timedelta(hours=1), now=now)
        with self.assertRaises(ValidationError):
            services.snooze_occurrence(self.user, self.occ.pk, now + timedelta(days=40), now=now)


class ConstraintAndOwnershipTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")
        self.other = make_user("b@example.com")
        self.rent = make_commitment(self.user)
        self.occ = self.rent.occurrences.first()

    def occurrence_kwargs(self, **kw):
        data = dict(commitment=self.rent, user=self.user, due_date=d(2030, 1, 5), amount_type="FIXED",
                    expected_amount=Decimal("10"), title_snapshot="Rent", category_snapshot="RENT")
        data.update(kw)
        return data

    def test_duplicate_occurrence_rejected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            PaymentOccurrence.objects.create(**self.occurrence_kwargs(due_date=self.occ.due_date))

    def test_unknown_commitment_cannot_have_amount(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Commitment.objects.create(user=self.user, title="X", category="OTHER", frequency="MONTHLY",
                                      amount_type="UNKNOWN", amount=Decimal("5"), start_date=TODAY, due_day=5)

    def test_confirmation_amount_must_be_positive(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            PaymentConfirmation.objects.create(occurrence=self.occ, user=self.user, amount=Decimal("0"), paid_on=TODAY)

    def test_ownership_is_enforced_on_save(self):
        with self.assertRaises(ValidationError):
            PaymentOccurrence.objects.create(**self.occurrence_kwargs(user=self.other))
        with self.assertRaises(ValidationError):
            PaymentConfirmation.objects.create(occurrence=self.occ, user=self.other, amount=Decimal("5"), paid_on=TODAY)


class TimetableTests(TestCase):
    def test_same_date_grouping_cumulative_and_previous_block(self):
        user = make_user("a@example.com")
        rent = make_commitment(user)
        make_commitment(user, title="Water", category="UTILITY", amount=Decimal("1500"), start_date=d(2025, 7, 5))
        make_commitment(user, title="Insurance", category="OTHER", amount=Decimal("3000"),
                        start_date=d(2025, 7, 20), due_day=20)
        july_rent = rent.occurrences.get(due_date=d(2025, 7, 5))
        services.confirm_payment(user, july_rent.pk, Decimal("4000"), TODAY, today=TODAY)
        tt = build_timetable(user, 2025, 7, TODAY)
        first, second = tt["groups"]
        self.assertEqual((len(first["items"]), first["scheduled"], first["cumulative"]), (2, Decimal("11500"), Decimal("11500")))
        self.assertEqual((second["scheduled"], second["cumulative"]), (Decimal("3000"), Decimal("14500")))
        self.assertEqual((tt["totals"]["scheduled"], tt["totals"]["paid"], tt["totals"]["remaining"]),
                         (Decimal("14500"), Decimal("4000"), Decimal("10500")))
        self.assertEqual(len(tt["previous"]["items"]), 1)
        self.assertEqual(tt["previous"]["remaining_total"], Decimal("10000"))

    def test_other_users_data_is_never_included(self):
        mine, theirs = make_user("a@example.com"), make_user("b@example.com")
        make_commitment(theirs, start_date=d(2025, 7, 5))
        self.assertEqual(build_timetable(mine, 2025, 7, TODAY)["groups"], [])


class CommitmentFormTests(TestCase):
    def data(self, **kw):
        base = {"title": "Test", "category": "RENT", "frequency": "MONTHLY", "amount_type": "FIXED", "amount": "1000",
                "start_date": "2025-03-17", "due_day": "", "installment_count": "", "end_date": "",
                "payment_method_nickname": "", "debit_time": "", "notes": ""}
        base.update(kw)
        return base

    def test_blank_due_day_uses_start_day(self):
        form = CommitmentForm(self.data())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.instance.due_day, 17)

    def test_one_time_clears_recurring_fields(self):
        form = CommitmentForm(self.data(frequency="ONE_TIME", due_day="7", installment_count="3"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual((form.instance.due_day, form.instance.installment_count), (None, None))

    def test_unknown_amount_clears_amount(self):
        form = CommitmentForm(self.data(amount_type="UNKNOWN", amount="500"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.instance.amount)

    def test_loan_rules(self):
        self.assertIn("installment_count", CommitmentForm(self.data(category="LOAN_EMI")).errors)
        self.assertIn("amount_type", CommitmentForm(self.data(category="LOAN_EMI", installment_count="6",
                                                              amount_type="UNKNOWN")).errors)
        self.assertIn("frequency", CommitmentForm(self.data(category="LOAN_EMI", installment_count="6",
                                                            frequency="YEARLY")).errors)

    def test_end_before_start_rejected(self):
        self.assertIn("end_date", CommitmentForm(self.data(end_date="2025-01-01")).errors)

    def test_card_number_in_nickname_rejected(self):
        self.assertIn("payment_method_nickname",
                      CommitmentForm(self.data(payment_method_nickname="4111 1111 1111 1111")).errors)


class PaymentViewTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user = make_user("a@example.com")
        self.other = make_user("b@example.com")
        self.client.force_login(self.user)

    def bill(self, user=None, **kw):
        data = dict(today=self.today, title="Electricity", category="UTILITY", amount=Decimal("1200"),
                    start_date=self.today, due_day=self.today.day)
        data.update(kw)
        return make_commitment(user or self.user, **data)

    def test_pages_require_login(self):
        self.client.logout()
        for name, args in [("commitment_list", []), ("commitment_new", []), ("schedule", []),
                           ("commitment_detail", [1]), ("occurrence_detail", [1])]:
            response = self.client.get(reverse(f"payments:{name}", args=args))
            self.assertEqual(response.status_code, 302, name)
            self.assertIn(reverse("accounts:login"), response["Location"])

    def test_create_commitment_builds_schedule(self):
        data = {"title": "Electricity", "category": "UTILITY", "frequency": "MONTHLY", "amount_type": "ESTIMATED",
                "amount": "1800", "start_date": self.today.isoformat(), "due_day": "", "installment_count": "",
                "end_date": "", "payment_method_nickname": "", "debit_time": "", "notes": ""}
        response = self.client.post(reverse("payments:commitment_new"), data)
        commitment = Commitment.objects.get()
        self.assertRedirects(response, reverse("payments:commitment_detail", args=[commitment.pk]))
        self.assertEqual(commitment.user, self.user)
        self.assertGreaterEqual(commitment.occurrences.count(), 12)

    def test_create_loan_redirects_to_loan_page(self):
        data = {"title": "Car loan", "category": "LOAN_EMI", "frequency": "MONTHLY", "amount_type": "FIXED",
                "amount": "5000", "start_date": self.today.isoformat(), "due_day": "", "installment_count": "6",
                "end_date": "", "payment_method_nickname": "", "debit_time": "", "notes": ""}
        response = self.client.post(reverse("payments:commitment_new"), data)
        loan = Commitment.objects.get()
        self.assertRedirects(response, reverse("loans:loan_detail", args=[loan.pk]))
        self.assertEqual(loan.occurrences.count(), 6)

    def test_invalid_loan_is_rejected(self):
        data = {"title": "Bad", "category": "LOAN_EMI", "frequency": "MONTHLY", "amount_type": "FIXED", "amount": "5000",
                "start_date": self.today.isoformat(), "due_day": "", "installment_count": "", "end_date": "",
                "payment_method_nickname": "", "debit_time": "", "notes": ""}
        response = self.client.post(reverse("payments:commitment_new"), data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Commitment.objects.count(), 0)

    def test_confirm_view_is_idempotent_for_repeated_submissions(self):
        occ = self.bill().occurrences.get(due_date=self.today)
        url = reverse("payments:occurrence_confirm", args=[occ.pk])
        payload = {"amount": "500", "paid_on": self.today.isoformat(), "note": "", "submission_token": str(uuid.uuid4())}
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(PaymentConfirmation.objects.count(), 1)

    def test_overpayment_shows_error_and_saves_nothing(self):
        occ = self.bill().occurrences.get(due_date=self.today)
        response = self.client.post(reverse("payments:occurrence_confirm", args=[occ.pk]), {
            "amount": "5000", "paid_on": self.today.isoformat(), "note": "", "submission_token": str(uuid.uuid4())})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "remaining amount")
        self.assertEqual(PaymentConfirmation.objects.count(), 0)

    def test_undo_view(self):
        occ = self.bill().occurrences.get(due_date=self.today)
        conf, _ = services.confirm_payment(self.user, occ.pk, Decimal("300"), self.today)
        response = self.client.post(reverse("payments:confirmation_undo", args=[conf.pk]))
        self.assertRedirects(response, reverse("payments:occurrence_detail", args=[occ.pk]))
        conf.refresh_from_db()
        self.assertTrue(conf.is_reversed)

    def test_users_cannot_see_or_change_each_others_records(self):
        theirs = self.bill(user=self.other)
        occ = theirs.occurrences.get(due_date=self.today)
        conf, _ = services.confirm_payment(self.other, occ.pk, Decimal("100"), self.today)
        checks = [
            ("get", reverse("payments:commitment_detail", args=[theirs.pk])),
            ("get", reverse("payments:commitment_edit", args=[theirs.pk])),
            ("get", reverse("payments:occurrence_detail", args=[occ.pk])),
            ("post", reverse("payments:occurrence_confirm", args=[occ.pk])),
            ("post", reverse("payments:occurrence_bill", args=[occ.pk])),
            ("post", reverse("payments:occurrence_snooze", args=[occ.pk])),
            ("post", reverse("payments:confirmation_undo", args=[conf.pk])),
            ("post", reverse("payments:commitment_deactivate", args=[theirs.pk])),
        ]
        for method, url in checks:
            response = getattr(self.client, method)(url)
            self.assertEqual(response.status_code, 404, url)
        conf.refresh_from_db()
        self.assertFalse(conf.is_reversed)

    def test_schedule_page_handles_bad_month(self):
        self.bill()
        for month in ["", "abc", "2025-13", "1900-01"]:
            self.assertEqual(self.client.get(reverse("payments:schedule"), {"month": month}).status_code, 200)

    def test_list_shows_payment_needing_confirmation(self):
        self.bill()
        response = self.client.get(reverse("payments:commitment_list"))
        self.assertContains(response, "Needs your confirmation")
        self.assertContains(response, "Electricity")
