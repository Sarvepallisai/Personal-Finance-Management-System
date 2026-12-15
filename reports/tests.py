from datetime import timedelta
from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from payments import services as pay
from payments.testutils import make_commitment, make_user

from . import analytics


class AnalyticsTests(SimpleTestCase):
    def test_nice_axis(self):
        self.assertEqual(analytics.nice_axis(7500), (8000.0, 2000.0))
        self.assertEqual(analytics.nice_axis(0), (4000.0, 1000.0))
        for value in (1, 99, 1000, 4321, 123456, 9999999):
            axis, step = analytics.nice_axis(value)
            self.assertGreaterEqual(axis, value)
            self.assertEqual(axis, step * 4)

    def test_percentages_add_up_to_100(self):
        self.assertEqual(sorted(analytics.allocate_percentages([Decimal(1)] * 3)), [33, 33, 34])
        for values in ([Decimal("10000"), Decimal("2500"), Decimal("1"), Decimal("333.33")], [Decimal(5)]):
            self.assertEqual(sum(analytics.allocate_percentages(values)), 100)
        self.assertEqual(analytics.allocate_percentages([]), [])

    def test_greeting_changes_with_time(self):
        self.assertEqual(
            [str(analytics.greeting(h)) for h in (6, 13, 20)], ["Good morning", "Good afternoon", "Good evening"])


class DashboardTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user, self.other = make_user("a@example.com", "Asha"), make_user("b@example.com")
        self.client.force_login(self.user)
        self.url = reverse("reports:dashboard")

    def bill(self, user=None, **kw):
        data = dict(today=self.today, title="Electricity", category="UTILITY", amount=Decimal("1200"),
                    start_date=self.today, due_day=self.today.day)
        data.update(kw)
        return make_commitment(user or self.user, **data)

    def day(self, response):
        return response.context["data"]["chart"]["days"][0]

    def test_empty_dashboard_renders(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Add payment")
        self.assertContains(response, "Good")
        self.assertEqual(response.context["data"]["chart"]["days"], [])
        self.assertNotContains(response, 'id="pf-popup"')

    def test_totals_chart_data_and_popup(self):
        self.bill()
        response = self.client.get(self.url)
        chart = response.context["data"]["chart"]
        self.assertContains(response, 'id="pf-chart-data"')
        self.assertContains(response, 'id="pf-popup"')
        self.assertGreaterEqual(chart["axisMax"], 1200)
        self.assertEqual(self.day(response)["needs"], 1200.0)
        self.assertEqual(response.context["data"]["tt"]["totals"]["scheduled"], Decimal("1200"))
        self.assertEqual(response.context["attention_count"], 1)

    def test_partial_payment_splits_the_bar(self):
        occ = self.bill().occurrences.get(due_date=self.today)
        pay.confirm_payment(self.user, occ.pk, Decimal("500"), self.today)
        day = self.day(self.client.get(self.url))
        self.assertEqual((day["paid"], day["needs"], day["upcoming"]), (500.0, 700.0, 0.0))

    def test_snoozed_payment_is_not_in_the_popup(self):
        occ = self.bill().occurrences.get(due_date=self.today)
        pay.snooze_occurrence(self.user, occ.pk, timezone.now() + timedelta(hours=2))
        self.assertNotContains(self.client.get(self.url), 'id="pf-popup"')

    def test_unknown_amount_is_counted_but_never_charted(self):
        self.bill(title="Card", category="CREDIT_CARD", amount_type="UNKNOWN", amount=None)
        response = self.client.get(self.url)
        self.assertEqual(self.day(response)["total"], 0.0)
        self.assertEqual(self.day(response)["unknown"], 1)
        self.assertEqual(response.context["data"]["tt"]["totals"]["scheduled"], Decimal("0"))

    def test_category_percentages_and_total(self):
        self.bill()
        self.bill(title="Rent", category="RENT", amount=Decimal("3800"))
        data = self.client.get(self.url).context["data"]
        self.assertEqual(sum(c["percent"] for c in data["categories"]), 100)
        self.assertEqual(data["total"], Decimal("5000"))
        self.assertEqual([c["key"] for c in data["categories"]], ["RENT", "UTILITY"])

    def test_other_users_data_never_appears(self):
        self.bill(user=self.other, title="Secret Rent")
        response = self.client.get(self.url)
        self.assertNotContains(response, "Secret Rent")
        self.assertEqual(response.context["data"]["chart"]["days"], [])

    def test_month_navigation_and_bad_values(self):
        for value in ("", "abc", "2025-13", "2099-01", "1900-01"):
            self.assertEqual(self.client.get(self.url, {"month": value}).status_code, 200)
        self.assertEqual(self.client.get(self.url, {"month": "2025-03"}).context["month_date"].month, 3)

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)


class ReportViewTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user, self.other = make_user("a@example.com"), make_user("b@example.com")
        self.client.force_login(self.user)
        self.url = reverse("reports:reports")
        self.rent = make_commitment(self.user, today=self.today, title="Rent", amount=Decimal("5000"),
                                    start_date=self.today, due_day=self.today.day)
        self.power = make_commitment(self.user, today=self.today, title="Power", category="UTILITY",
                                     amount_type="ESTIMATED", amount=Decimal("1000"),
                                     start_date=self.today, due_day=self.today.day)

    def test_every_tab_renders(self):
        for view in ("summary", "history", "forecast", "loans", "bad"):
            self.assertEqual(self.client.get(self.url, {"view": view}).status_code, 200, view)

    def test_summary_has_datewise_and_category_data(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Date-wise payments")
        self.assertContains(response, "Category breakdown")
        self.assertEqual(response.context["data"]["tt"]["totals"]["scheduled"], Decimal("6000"))

    def test_history_shows_confirmations_and_undone_rows(self):
        occ = self.rent.occurrences.get(due_date=self.today)
        first, _created = pay.confirm_payment(self.user, occ.pk, Decimal("2000"), self.today)
        second, _created = pay.confirm_payment(self.user, occ.pk, Decimal("1000"), self.today)
        pay.reverse_confirmation(self.user, second.pk)
        response = self.client.get(self.url, {"view": "history"})
        self.assertEqual(response.context["total"], Decimal("2000"))
        self.assertContains(response, "Undone")

    def test_forecast_separates_fixed_estimated_and_unknown(self):
        make_commitment(self.user, today=self.today, title="Card", category="CREDIT_CARD", amount_type="UNKNOWN",
                        amount=None, start_date=self.today, due_day=self.today.day)
        rows = analytics.forecast(self.user, self.today, 3)
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertEqual((row["fixed"], row["estimated"], row["unknown"]), (Decimal("5000"), Decimal("1000"), 1))
            self.assertEqual(row["total"], Decimal("6000"))
        self.assertContains(self.client.get(self.url, {"view": "forecast", "months": "3"}), "never added to totals")

    def test_loan_tab_and_isolation(self):
        make_commitment(self.user, today=self.today, category="LOAN_EMI", title="Car loan", amount=Decimal("4000"),
                        start_date=self.today, due_day=self.today.day, installment_count=6)
        make_commitment(self.other, today=self.today, category="LOAN_EMI", title="Secret loan", amount=Decimal("1"),
                        start_date=self.today, due_day=self.today.day, installment_count=2)
        response = self.client.get(self.url, {"view": "loans"})
        self.assertContains(response, "Car loan")
        self.assertNotContains(response, "Secret loan")
        self.assertContains(response, "outstanding loan balance")

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
