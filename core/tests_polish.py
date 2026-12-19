from decimal import Decimal
from datetime import date

from django.test import Client, TestCase, SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from payments import services
from payments.testutils import make_commitment, make_user
from reminders.models import Notification
from reminders.services import process_user
from reports.analytics import greeting


class FreshFormTests(TestCase):
    def test_csrf_cookie_and_valid_login(self):
        make_user("fresh@example.com")
        client = Client(enforce_csrf_checks=True)
        login = reverse("accounts:login")
        response = client.get(login)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("csrftoken", client.cookies)
        response = client.post(login, {"identifier": "fresh@example.com", "password": "Sunrise#Lake47",
                                      "csrfmiddlewaretoken": client.cookies["csrftoken"].value})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.get(reverse("reports:dashboard")).status_code, 200)

    def test_missing_cookie_never_accepts_login_and_offers_recovery(self):
        make_user("fresh@example.com")
        client = Client(enforce_csrf_checks=True)
        response = client.post(reverse("accounts:login"),
                               {"identifier": "fresh@example.com", "password": "Sunrise#Lake47"})
        self.assertContains(response, "Please try again", status_code=403)
        self.assertNotIn("_auth_user_id", client.session)
        self.assertIn("no-store", response["Cache-Control"])


class DisplayAndReminderTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user = make_user("polish@example.com")
        self.client.force_login(self.user)

    def test_form_payment_name_and_autofill(self):
        r = self.client.get(reverse("payments:commitment_new"))
        self.assertContains(r, "Payment name")
        self.assertContains(r, 'autocomplete="off"')
        self.assertContains(r, "data-loan-preview")
        r = self.client.get(reverse("payments:commitment_new"), {"category":"CREDIT_CARD"})
        self.assertEqual(r.context["form"]["amount_type"].value(), "UNKNOWN")

    def test_paid_reminder_resolves_and_undo_makes_it_actionable_again(self):
        bill = make_commitment(self.user, today=self.today, start_date=self.today, due_day=self.today.day,
                               amount=Decimal("5000"))
        occ = bill.occurrences.get(due_date=self.today)
        process_user(self.user)
        note = Notification.objects.get(user=self.user, occurrence=occ, channel="IN_APP")
        detail = reverse("payments:occurrence_detail", args=[occ.pk])
        self.assertEqual(self.client.get(detail).context["pf_unread"], 1)
        services.confirm_payment(self.user, occ.pk, Decimal("2000"), self.today)
        self.assertEqual(self.client.get(detail).context["pf_unread"], 1)
        conf, _ = services.confirm_payment(self.user, occ.pk, Decimal("3000"), self.today)
        response = self.client.get(detail)
        self.assertEqual(response.context["pf_unread"], 0)
        self.assertEqual(response.context["pf_recent"], [])
        self.assertContains(self.client.get(reverse("reminders:notifications")), "Resolved")
        self.assertTrue(Notification.objects.filter(pk=note.pk).exists())
        services.reverse_confirmation(self.user, conf.pk)
        self.assertEqual(self.client.get(detail).context["pf_unread"], 1)

    def test_unknown_rows_labeled_on_four_pages(self):
        bill = make_commitment(self.user, today=self.today, start_date=self.today, due_day=self.today.day,
                               category="CREDIT_CARD", amount_type="UNKNOWN", amount=None)
        for route in ("reports:dashboard", "reports:reports", "payments:schedule", "payments:calendar"):
            response = self.client.get(reverse(route))
            self.assertContains(response, "Amount pending")

    def test_loan_first_and_last_installment_dates(self):
        loan = make_commitment(self.user, today=self.today, category="LOAN_EMI",
                               start_date=date(2026, 12, 19), due_day=19, installment_count=12)
        r = self.client.get(reverse("loans:loan_detail", args=[loan.pk]))
        self.assertContains(r, "First installment")
        self.assertContains(r, "Last installment")
        self.assertContains(r, "19 Nov 2027")


class GreetingTests(SimpleTestCase):
    def test_night_preserves_evening(self):
        self.assertEqual(str(greeting(20)), "Good evening")
        self.assertEqual(str(greeting(21)), "Good night")
