from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from payments import scheduling
from payments.models import PaymentConfirmation
from payments.testutils import make_commitment, make_user


class LoanViewTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user = make_user("a@example.com")
        self.client.force_login(self.user)
        year, month = scheduling.shift_month(self.today.year, self.today.month, -3)
        self.loan = make_commitment(
            self.user, today=self.today, category="LOAN_EMI", title="Home loan", amount=Decimal("5000"),
            start_date=self.today.replace(year=year, month=month, day=5), due_day=5, installment_count=6,
        )

    def test_detail_page_never_claims_principal(self):
        response = self.client.get(reverse("loans:loan_detail", args=[self.loan.pk]))
        self.assertContains(response, "outstanding loan balance")
        self.assertContains(response, "Remaining scheduled installments")
        self.assertContains(response, "of 6 installments paid")

    def test_list_page(self):
        response = self.client.get(reverse("loans:loan_list"))
        self.assertContains(response, "Home loan")

    def test_earlier_installments_need_the_checkbox(self):
        url = reverse("loans:loan_confirm_earlier", args=[self.loan.pk])
        self.client.post(url)
        self.assertEqual(PaymentConfirmation.objects.count(), 0)
        past = self.loan.occurrences.filter(due_date__lt=self.today).count()
        self.client.post(url, {"agree": "on"})
        self.assertEqual(PaymentConfirmation.objects.count(), past)
        self.assertGreaterEqual(past, 3)

    def test_other_user_gets_404(self):
        other = make_user("b@example.com")
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("loans:loan_detail", args=[self.loan.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("loans:loan_confirm_earlier", args=[self.loan.pk]),
                                          {"agree": "on"}).status_code, 404)
        self.assertEqual(PaymentConfirmation.objects.count(), 0)

    def test_login_required(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("loans:loan_list")).status_code, 302)
