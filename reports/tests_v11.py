import csv
import io
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from payments import services as pay
from payments.testutils import make_commitment, make_user

from . import analytics
from .exports import safe_cell


def rows_of(response):
    text = response.content.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


class CsvSafetyTests(TestCase):
    def test_formula_cells_are_neutralised(self):
        for value in ("=SUM(A1)", "+1", "-1+2", "@x", "\tcmd"):
            self.assertTrue(safe_cell(value).startswith("'"), value)
        self.assertEqual(safe_cell(Decimal("5")), "5.00")
        self.assertEqual(safe_cell(None), "")
        self.assertEqual(safe_cell("Rent"), "Rent")


class ExportAndPrintTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user, self.other = make_user("a@example.com"), make_user("b@example.com")
        self.client.force_login(self.user)
        self.rent = make_commitment(self.user, today=self.today, title="=HYPERLINK(\"x\")", amount=Decimal("5000"),
                                    start_date=self.today, due_day=self.today.day)
        make_commitment(self.other, today=self.today, title="Other persons bill", start_date=self.today, due_day=self.today.day)
        self.month = self.today.strftime("%Y-%m")

    def test_payments_csv(self):
        response = self.client.get(reverse("reports:export_csv", args=["payments"]), {"month": self.month})
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])
        self.assertIn(f"pfms-payments-{self.month}.csv", response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))
        table = rows_of(response)
        self.assertEqual(len(table), 2)
        self.assertTrue(table[1][1].startswith("'="))
        self.assertEqual(table[1][5], "5000.00")
        self.assertNotIn("Other persons bill", response.content.decode())

    def test_confirmations_commitments_and_forecast_csv(self):
        occ = self.rent.occurrences.get(due_date=self.today)
        pay.confirm_payment(self.user, occ.pk, Decimal("1000"), self.today)
        conf = rows_of(self.client.get(reverse("reports:export_csv", args=["confirmations"]), {"month": self.month}))
        self.assertEqual((len(conf), conf[1][3]), (2, "1000.00"))
        com = rows_of(self.client.get(reverse("reports:export_csv", args=["commitments"])))
        self.assertEqual(len(com), 2)
        fc = rows_of(self.client.get(reverse("reports:export_csv", args=["forecast"]), {"months": "3"}))
        self.assertEqual(len(fc), 4)

    def test_unknown_kind_and_login(self):
        self.assertEqual(self.client.get(reverse("reports:export_csv", args=["bogus"])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("reports:export_csv", args=["payments"])).status_code, 302)

    def test_print_plan(self):
        response = self.client.get(reverse("reports:print_plan"), {"month": self.month})
        self.assertContains(response, "Payment plan")
        self.assertContains(response, "PFMS does not make payments")
        self.assertNotContains(response, "Other persons bill")
        self.client.logout()
        self.assertEqual(self.client.get(reverse("reports:print_plan")).status_code, 302)


class InsightTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user = make_user("a@example.com")
        self.client.force_login(self.user)

    def test_insight_numbers(self):
        make_commitment(self.user, today=self.today, title="Today", amount=Decimal("1000"), start_date=self.today, due_day=self.today.day)
        make_commitment(self.user, today=self.today, title="Card", category="CREDIT_CARD", amount_type="UNKNOWN", amount=None,
                        start_date=self.today, due_day=self.today.day)
        occ = self.user.payment_occurrences.get(title_snapshot="Today", due_date=self.today)
        pay.confirm_payment(self.user, occ.pk, Decimal("400"), self.today)
        data = analytics.dashboard_data(self.user, self.today.year, self.today.month, self.today)
        ins = analytics.insights(self.user, self.today, data)
        self.assertEqual(ins["next7"], Decimal("600"))
        self.assertGreaterEqual(ins["next30"], Decimal("600"))
        self.assertEqual(ins["overdue_total"], Decimal("600"))
        self.assertGreaterEqual(ins["unknown30"], 1)
        self.assertEqual(ins["paid_percent"], 40)

    def test_dashboard_and_reports_show_insights_picker_and_previous_card(self):
        make_commitment(self.user, today=self.today, amount=Decimal("1000"), start_date=self.today, due_day=self.today.day)
        for url in (reverse("reports:dashboard"), reverse("reports:reports")):
            response = self.client.get(url)
            self.assertContains(response, "Insights")
            self.assertContains(response, "You need to arrange")
            self.assertContains(response, 'name="y"')
        self.assertContains(self.client.get(reverse("reports:dashboard")), "Earlier unconfirmed")
        self.assertEqual(self.client.get(reverse("reports:reports"), {"view": "history", "m": "2", "y": "2026"}).status_code, 200)

    def test_empty_account_has_friendly_insights(self):
        self.assertContains(self.client.get(reverse("reports:dashboard")), "Insights will appear")

    def test_forecast_has_running_total(self):
        make_commitment(self.user, today=self.today, amount=Decimal("1000"), start_date=self.today, due_day=self.today.day)
        rows = self.client.get(reverse("reports:reports"), {"view": "forecast", "months": "3"}).context["rows"]
        self.assertEqual([r["cumulative"] for r in rows], [Decimal("1000"), Decimal("2000"), Decimal("3000")])
