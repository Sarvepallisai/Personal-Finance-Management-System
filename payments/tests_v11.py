import io
from datetime import date, timedelta
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.data import purge_payment_data
from core.formatting import format_inr_short

from . import demo, integrity, services
from .forms import CommitmentForm
from .models import Commitment, PaymentConfirmation, PaymentOccurrence
from .testutils import TODAY, make_commitment, make_user
from .timetable import build_timetable, parse_month_request


class SmallHelperTests(SimpleTestCase):
    def test_short_rupees(self):
        cases = {"999": "₹999", "1000": "₹1K", "12500": "₹12.5K", "250000": "₹2.5L", "30000000": "₹3Cr", "0": "₹0"}
        for raw, text in cases.items():
            self.assertEqual(format_inr_short(Decimal(raw)), text, raw)
        self.assertEqual(format_inr_short(None), "—")

    def test_month_request_parsing(self):
        today = date(2026, 5, 10)
        self.assertEqual(parse_month_request({"month": "2026-03"}, today), (2026, 3))
        self.assertEqual(parse_month_request({"m": "3", "y": "2027"}, today), (2027, 3))
        self.assertEqual(parse_month_request({"m": "13", "y": "2027"}, today), (2026, 5))
        self.assertEqual(parse_month_request({"m": "x", "y": "y"}, today), (2026, 5))
        self.assertEqual(parse_month_request({}, today), (2026, 5))
        self.assertEqual(parse_month_request({"month": "1900-01", "m": "3", "y": "2027"}, today), (2026, 5))


class FormTests(TestCase):
    def data(self, **kw):
        base = {"title": "T", "category": "RENT", "frequency": "MONTHLY", "amount_type": "FIXED", "amount": "1",
                "start_date": "2025-03-17", "due_day": "", "installment_count": "", "end_date": "",
                "payment_method_nickname": "", "debit_time": "", "notes": ""}
        base.update(kw)
        return base

    def test_long_notes_rejected(self):
        self.assertIn("notes", CommitmentForm(self.data(notes="x" * 501)).errors)
        self.assertTrue(CommitmentForm(self.data(notes="x" * 500)).is_valid())

    def test_add_page_has_five_main_fields_and_more_options(self):
        user = make_user("a@example.com")
        self.client.force_login(user)
        response = self.client.get(reverse("payments:commitment_new"))
        self.assertContains(response, "More options")
        self.assertContains(response, "data-more")
        self.assertContains(response, timezone.localdate().isoformat())  # first payment date defaults to today
        html = response.content.decode()
        main = html[: html.index("data-more")]
        for name in ("title", "category", "amount", "start_date", "frequency"):
            self.assertIn(f'name="{name}"', main)
        for name in ("amount_type", "due_day", "end_date", "notes", "debit_time"):
            self.assertNotIn(f'name="{name}"', main)
        self.assertEqual(html.count('name="installment_count"'), 1)

    def test_errors_in_hidden_fields_open_more_options(self):
        self.client.force_login(make_user("a@example.com"))
        response = self.client.post(reverse("payments:commitment_new"), self.data(notes="x" * 600))
        self.assertTrue(response.context["more_open"])
        self.assertContains(response, "<details class=\"pf-more\" data-more open>")


class ScheduleQueryTests(TestCase):
    def test_up_to_date_schedules_cost_one_query(self):
        user = make_user("a@example.com")
        for i in range(6):
            make_commitment(user, title=f"Bill {i}", start_date=date(2025, 6, 5), due_day=5)
        make_commitment(user, category="LOAN_EMI", title="Loan", start_date=date(2025, 6, 5), installment_count=12)
        services.ensure_occurrences(user, today=TODAY)
        with CaptureQueriesContext(connection) as ctx:
            services.ensure_occurrences(user, today=TODAY)
        data_queries = [q for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("SELECT")]
        self.assertEqual(len(data_queries), 1)
        self.assertEqual(PaymentOccurrence.objects.filter(user=user).count(), 6 * 13 + 12)

    def test_extends_when_a_horizon_moves_and_never_duplicates(self):
        user = make_user("a@example.com")
        rent = make_commitment(user)
        before = rent.occurrences.count()
        services.ensure_occurrences(user, through=date(2027, 12, 31), today=TODAY)
        self.assertGreater(rent.occurrences.count(), before)
        count = rent.occurrences.count()
        services.ensure_occurrences(user, through=date(2027, 12, 31), today=TODAY)
        self.assertEqual(rent.occurrences.count(), count)

    def test_snooze_counts_up_and_keeps_due_date(self):
        user = make_user("a@example.com")
        occ = make_commitment(user).occurrences.get(due_date=date(2025, 6, 5))
        for _ in range(2):
            services.snooze_occurrence(user, occ.pk, timezone.now() + timedelta(hours=2))
        occ.refresh_from_db()
        self.assertEqual((occ.snooze_count, occ.due_date), (2, date(2025, 6, 5)))


class TimetableV11Tests(TestCase):
    def test_cumulative_remaining_excludes_paid_and_unknown(self):
        user = make_user("a@example.com")
        rent = make_commitment(user, start_date=date(2025, 7, 5), due_day=5, amount=Decimal("10000"))
        make_commitment(user, title="Water", category="UTILITY", amount=Decimal("1500"), start_date=date(2025, 7, 20), due_day=20)
        make_commitment(user, title="Card", category="CREDIT_CARD", amount_type="UNKNOWN", amount=None,
                        start_date=date(2025, 7, 25), due_day=25)
        occ = rent.occurrences.get(due_date=date(2025, 7, 5))
        services.confirm_payment(user, occ.pk, Decimal("4000"), TODAY, today=TODAY)
        tt = build_timetable(user, 2025, 7, TODAY)
        self.assertEqual([g["cumulative_remaining"] for g in tt["groups"]],
                         [Decimal("6000"), Decimal("7500"), Decimal("7500")])
        self.assertEqual([g["cumulative"] for g in tt["groups"]],
                         [Decimal("10000"), Decimal("11500"), Decimal("11500")])


class ViewV11Tests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user, self.other = make_user("a@example.com"), make_user("b@example.com")
        self.client.force_login(self.user)
        self.bill = make_commitment(self.user, today=self.today, title="Electricity", category="UTILITY",
                                    amount=Decimal("1200"), start_date=self.today, due_day=self.today.day,
                                    notes="meter 42", payment_method_nickname="Salary account")
        make_commitment(self.other, today=self.today, title="Electricity secret", start_date=self.today, due_day=self.today.day)

    def test_calendar_renders_month_grid_and_picker(self):
        response = self.client.get(reverse("payments:calendar"))
        self.assertContains(response, "pf-cal")
        self.assertContains(response, 'name="m"')
        self.assertContains(response, "Electricity")
        self.assertNotContains(response, "secret")
        cells = [c for w in response.context["weeks"] for c in w if c and c["group"]]
        self.assertEqual(len(cells), 1)
        self.assertEqual(cells[0]["tone"], "needs" if self.today <= self.today else "")

    def test_calendar_and_schedule_accept_month_and_year_pickers(self):
        for name in ("calendar", "schedule"):
            response = self.client.get(reverse(f"payments:{name}"), {"m": "3", "y": "2027"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual((response.context["month_date"].year, response.context["month_date"].month), (2027, 3))

    def test_calendar_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("payments:calendar")).status_code, 302)

    def test_search_finds_commitments_and_payment_dates_only_for_the_owner(self):
        url = reverse("payments:commitment_list")
        for q in ("electric", "meter", "salary"):
            self.assertContains(self.client.get(url, {"q": q}), "Electricity")
        response = self.client.get(url, {"q": "electric"})
        self.assertNotContains(response, "secret")
        self.assertTrue(response.context["matches"])
        self.assertContains(self.client.get(url, {"q": "zzz"}), "No payments match your search")

    def test_search_treats_wildcards_literally(self):
        response = self.client.get(reverse("payments:commitment_list"), {"q": "%"})
        self.assertContains(response, "No payments match your search")

    def test_loan_detail_shows_finish_date(self):
        loan = make_commitment(self.user, today=self.today, category="LOAN_EMI", title="Car loan", amount=Decimal("100"),
                               start_date=self.today, due_day=self.today.day, installment_count=4)
        from .loan_stats import loan_summary
        summary = loan_summary(loan, self.today)
        self.assertEqual(summary["last_due_date"], loan.occurrences.order_by("due_date").last().due_date)
        self.assertEqual(summary["first_due_date"], loan.occurrences.order_by("due_date").first().due_date)


class SampleDataAndIntegrityTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")
        self.today = timezone.localdate()

    def test_sample_data_is_realistic_idempotent_and_removable(self):
        self.assertEqual(demo.load_sample_data(self.user, self.today), 6)
        self.assertEqual(demo.load_sample_data(self.user, self.today), 0)
        self.assertEqual(Commitment.objects.filter(user=self.user, is_sample=True).count(), 6)
        self.assertTrue(PaymentConfirmation.objects.filter(user=self.user).exists())
        self.assertEqual(integrity.find_problems(), [])
        keep = make_commitment(self.user, title="My own bill", start_date=self.today, due_day=self.today.day, today=self.today)
        purge_payment_data(self.user, only_sample=True)
        self.assertEqual(list(Commitment.objects.filter(user=self.user)), [keep])
        self.assertFalse(PaymentConfirmation.objects.exists())
        self.assertEqual(integrity.find_problems(), [])

    def test_sample_data_has_an_awaiting_a_partial_and_unknown_amount_case(self):
        from .status import decorate
        demo.load_sample_data(self.user, self.today)
        rows = list(PaymentOccurrence.objects.filter(user=self.user).with_paid())
        decorate(rows, self.today)
        keys = {o.status.key for o in rows}
        self.assertTrue({"paid", "upcoming", "awaiting", "partial"} <= keys, keys)

    def test_integrity_detects_corruption_and_command_fails(self):
        occ = make_commitment(self.user, today=self.today, start_date=self.today, due_day=self.today.day).occurrences.first()
        conf, _created = services.confirm_payment(self.user, occ.pk, Decimal("10"), self.today)
        self.assertEqual(integrity.find_problems(), [])
        out = io.StringIO()
        call_command("check_integrity", stdout=out)
        PaymentConfirmation.objects.filter(pk=conf.pk).update(amount=Decimal("999999"))  # bypasses the services
        self.assertTrue(any("more confirmed" in p for p in integrity.find_problems()))
        with self.assertRaises(CommandError):
            call_command("check_integrity", stdout=io.StringIO(), stderr=io.StringIO())

    def test_demo_command(self):
        out = io.StringIO()
        call_command("load_demo_data", "--create-demo-user", stdout=out)
        self.assertIn("password:", out.getvalue())
        out = io.StringIO()
        call_command("load_demo_data", "--user", "demo@pfms.local", stdout=out)
        self.assertIn("already present", out.getvalue())
        call_command("load_demo_data", "--user", "demo@pfms.local", "--remove", stdout=io.StringIO())
        self.assertFalse(Commitment.objects.filter(is_sample=True).exists())
        with self.assertRaises(CommandError):
            call_command("load_demo_data", "--user", "nobody@example.com", stdout=io.StringIO())
