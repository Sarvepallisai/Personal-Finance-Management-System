import json
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from payments import demo, services
from payments.models import Commitment, PaymentConfirmation, PaymentOccurrence
from payments.testutils import make_commitment, make_user
from reminders.models import Notification, ReminderSetting
from reminders.services import process_user

from .models import Profile

User = get_user_model()
PW = "Sunrise#Lake47"
NEW_PW = "Harvest#Moon92"


class RegistrationPageTests(TestCase):
    def test_no_placeholders_on_registration(self):
        response = self.client.get(reverse("accounts:register"))
        self.assertNotContains(response, "placeholder")
        self.assertNotContains(response, "98765")


class ManageBase(TestCase):
    def setUp(self):
        cache.clear()
        self.today = timezone.localdate()
        self.user, self.other = make_user("a@example.com"), make_user("b@example.com")
        self.client.force_login(self.user)
        self.mine = make_commitment(self.user, today=self.today, title="My rent", start_date=self.today, due_day=self.today.day)
        self.theirs = make_commitment(self.other, today=self.today, title="Their rent", start_date=self.today, due_day=self.today.day)
        occ = self.mine.occurrences.get(due_date=self.today)
        services.confirm_payment(self.user, occ.pk, Decimal("100"), self.today)
        ReminderSetting.objects.create(user=self.user, commitment=self.mine, days_before=[2])
        process_user(self.user)
        process_user(self.other)


class ManagePageTests(ManageBase):
    def test_page_and_login_required(self):
        self.assertContains(self.client.get(reverse("accounts:manage")), "Delete my account")
        self.client.logout()
        for name in ("manage", "export_json"):
            self.assertEqual(self.client.get(reverse(f"accounts:{name}")).status_code, 302)
        for name in ("contact", "password", "clear_data", "delete_account", "sample_add"):
            self.assertEqual(self.client.post(reverse(f"accounts:{name}")).status_code, 302)

    def test_export_contains_only_own_data_and_no_password(self):
        response = self.client.get(reverse("accounts:export_json"))
        self.assertIn("attachment", response["Content-Disposition"])
        payload = json.loads(response.content)
        text = response.content.decode()
        self.assertIn("My rent", text)
        self.assertNotIn("Their rent", text)
        self.assertNotIn("password", text.lower())
        self.assertEqual(payload["account"]["email"], "a@example.com")
        self.assertEqual(payload["payments"][0]["confirmations"][0]["amount"], "100.00")
        self.assertEqual(len(payload["commitments"]), 1)


class ContactAndPasswordTests(ManageBase):
    def post_contact(self, **kw):
        data = {"email": "new@example.com", "mobile": "98765 43210", "password": PW}
        data.update(kw)
        return self.client.post(reverse("accounts:contact"), data)

    def test_update_normalises_and_allows_sign_in_with_new_details(self):
        self.assertRedirects(self.post_contact(email="NEW@Example.com"), reverse("accounts:manage"))
        profile = Profile.objects.get(user=self.user)
        self.assertEqual((profile.email_normalized, profile.mobile), ("new@example.com", "+919876543210"))
        self.client.logout()
        self.assertTrue(self.client.login(username="9876543210", password=PW))

    def test_rejects_wrong_password_duplicates_and_empty(self):
        self.assertEqual(self.post_contact(password="nope").status_code, 200)
        self.assertEqual(self.post_contact(email="b@example.com").status_code, 200)
        self.assertEqual(self.post_contact(email="", mobile="").status_code, 200)
        self.assertEqual(Profile.objects.get(user=self.user).email_normalized, "a@example.com")

    def test_password_change_keeps_session(self):
        response = self.client.post(reverse("accounts:password"), {
            "old_password": PW, "new_password1": NEW_PW, "new_password2": NEW_PW})
        self.assertRedirects(response, reverse("accounts:manage"))
        self.assertEqual(self.client.get(reverse("accounts:manage")).status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PW))
        bad = self.client.post(reverse("accounts:password"), {
            "old_password": "wrong", "new_password1": NEW_PW, "new_password2": NEW_PW})
        self.assertEqual(bad.status_code, 200)


class DataRemovalTests(ManageBase):
    def test_sample_add_and_remove_views(self):
        self.client.post(reverse("accounts:sample_add"))
        self.assertTrue(demo.has_sample(self.user))
        self.client.post(reverse("accounts:sample_remove"))
        self.assertFalse(demo.has_sample(self.user))
        self.assertTrue(Commitment.objects.filter(pk=self.mine.pk).exists())

    def test_clear_needs_password_and_word_then_keeps_account_and_other_users(self):
        url = reverse("accounts:clear_data")
        self.assertEqual(self.client.post(url, {"password": "bad", "confirm_text": "DELETE"}).status_code, 200)
        self.assertEqual(self.client.post(url, {"password": PW, "confirm_text": "delete"}).status_code, 200)
        self.assertTrue(Commitment.objects.filter(user=self.user).exists())
        self.assertRedirects(self.client.post(url, {"password": PW, "confirm_text": "DELETE"}), reverse("accounts:manage"))
        self.assertFalse(Commitment.objects.filter(user=self.user).exists())
        self.assertFalse(PaymentOccurrence.objects.filter(user=self.user).exists())
        self.assertFalse(PaymentConfirmation.objects.filter(user=self.user).exists())
        self.assertFalse(Notification.objects.filter(user=self.user).exists())
        self.assertFalse(ReminderSetting.objects.filter(user=self.user).exists())
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())
        self.assertTrue(Commitment.objects.filter(user=self.other).exists())
        self.assertTrue(Notification.objects.filter(user=self.other).exists())

    def test_delete_account(self):
        url = reverse("accounts:delete_account")
        self.assertEqual(self.client.post(url, {"password": PW, "confirm_text": "nope"}).status_code, 200)
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())
        self.assertRedirects(self.client.post(url, {"password": PW, "confirm_text": "DELETE"}), reverse("accounts:login"))
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(Profile.objects.filter(email_normalized="a@example.com").exists())
        self.assertEqual(self.client.get(reverse("accounts:manage")).status_code, 302)
        self.assertTrue(User.objects.filter(pk=self.other.pk).exists())
        self.assertTrue(PaymentOccurrence.objects.filter(user=self.other).exists())

    def test_repeated_wrong_passwords_are_blocked(self):
        url = reverse("accounts:delete_account")
        for _ in range(5):
            self.client.post(url, {"password": "bad", "confirm_text": "DELETE"})
        response = self.client.post(url, {"password": PW, "confirm_text": "DELETE"})
        self.assertContains(response, "Too many failed attempts")
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())
