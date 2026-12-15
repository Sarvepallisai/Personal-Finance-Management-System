import contextlib
import io
import tempfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from django.core import mail
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Profile
from payments import services as pay
from payments.testutils import make_commitment, make_user

from .models import Notification, ReminderRun, ReminderSetting
from .services import Rules, latest_slot, process_user


def at(year, month, day, hour=10):
    return timezone.make_aware(datetime(year, month, day, hour, 0))


class SlotTests(SimpleTestCase):
    def test_default_schedule(self):
        rules = Rules()
        expected = {-8: None, -7: -7, -5: -7, -3: -3, -2: -3, -1: -1, 0: 0, 1: 1, 2: 1, 3: 1, 4: 4, 6: 4, 7: 7, 10: 10}
        for offset, slot in expected.items():
            self.assertEqual(latest_slot(offset, rules), slot, offset)

    def test_custom_schedule(self):
        rules = Rules(days_before=(), remind_on_due_day=False, overdue_first_day=2, overdue_repeat_days=5)
        self.assertIsNone(latest_slot(1, rules))
        self.assertEqual([latest_slot(o, rules) for o in (2, 6, 7, 12)], [2, 2, 7, 12])


class ProcessTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")
        self.rent = make_commitment(self.user, today=date(2025, 6, 1), title="Rent",
                                    start_date=date(2025, 6, 20), due_day=20, amount=Decimal("10000"))
        self.occ = self.rent.occurrences.get(due_date=date(2025, 6, 20))

    def count(self, **kw):
        return Notification.objects.filter(user=self.user, **kw).count()

    def test_nothing_before_the_window(self):
        self.assertEqual(process_user(self.user, now=at(2025, 6, 12)), 0)

    def test_same_slot_is_never_duplicated(self):
        self.assertEqual(process_user(self.user, now=at(2025, 6, 13)), 1)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 13, 15)), 0)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 14)), 0)
        note = Notification.objects.get()
        self.assertEqual((note.offset_days, note.channel, note.delivery_status), (-7, "IN_APP", "SENT"))

    def test_default_schedule_over_time(self):
        steps = [(13, 1), (17, 2), (19, 3), (20, 4), (21, 5), (22, 5), (23, 5), (24, 6), (27, 7)]
        for day, total in steps:
            process_user(self.user, now=at(2025, 6, day))
            self.assertEqual(self.count(), total, day)

    def test_missed_runs_create_only_the_latest_reminder(self):
        self.assertEqual(process_user(self.user, now=at(2025, 6, 30)), 1)
        self.assertEqual(Notification.objects.get().offset_days, 10)

    def test_paid_payment_gets_no_reminder_but_partial_does(self):
        pay.confirm_payment(self.user, self.occ.pk, Decimal("4000"), date(2025, 6, 20), today=date(2025, 6, 20))
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20)), 1)
        self.assertIn("6,000", Notification.objects.get().message)
        pay.confirm_payment(self.user, self.occ.pk, Decimal("6000"), date(2025, 6, 21), today=date(2025, 6, 21))
        self.assertEqual(process_user(self.user, now=at(2025, 6, 21)), 0)

    def test_snooze_hides_reminders_then_they_reappear_without_moving_the_due_date(self):
        self.occ.snoozed_until = at(2025, 6, 20, 12)
        self.occ.save()
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 10)), 0)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 13)), 1)
        self.occ.refresh_from_db()
        self.assertEqual(self.occ.due_date, date(2025, 6, 20))

    def test_per_payment_rules_override_defaults(self):
        ReminderSetting.objects.create(user=self.user, commitment=self.rent, days_before=[2], remind_on_due_day=False)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 13)), 0)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 18)), 1)
        self.assertEqual(Notification.objects.get().offset_days, -2)

    def test_email_channel(self):
        ReminderSetting.objects.create(user=self.user, email=True)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20)), 2)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["a@example.com"])
        self.assertEqual(Notification.objects.get(channel="EMAIL").delivery_status, "SENT")
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 11)), 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_simulated_sms_channel(self):
        Profile.objects.filter(user=self.user).update(mobile="+919876543210")
        ReminderSetting.objects.create(user=self.user, sms=True, in_app=False)
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "sms.txt"
            with self.settings(SMS_LOG_FILE=log), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(process_user(self.user, now=at(2025, 6, 20)), 1)
            self.assertIn("+919876543210", log.read_text(encoding="utf-8"))
        self.assertEqual(Notification.objects.get().channel, "SMS_SIM")

    def test_other_users_get_their_own_reminders_only(self):
        other = make_user("b@example.com")
        make_commitment(other, today=date(2025, 6, 1), title="Secret", start_date=date(2025, 6, 20), due_day=20)
        process_user(self.user, now=at(2025, 6, 20))
        self.assertEqual(Notification.objects.filter(user=other).count(), 0)
        process_user(other, now=at(2025, 6, 20))
        self.assertEqual(Notification.objects.filter(user=other).count(), 1)
        self.assertEqual(self.count(), 1)


class ConstraintTests(TestCase):
    def setUp(self):
        self.user, self.other = make_user("a@example.com"), make_user("b@example.com")
        self.commitment = make_commitment(self.user)

    def test_one_default_rule_set_per_user(self):
        ReminderSetting.objects.create(user=self.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ReminderSetting.objects.create(user=self.user)

    def test_one_rule_set_per_payment(self):
        ReminderSetting.objects.create(user=self.user, commitment=self.commitment)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ReminderSetting.objects.create(user=self.user, commitment=self.commitment)

    def test_ownership_checks(self):
        with self.assertRaises(ValidationError):
            ReminderSetting.objects.create(user=self.other, commitment=self.commitment)
        occ = self.commitment.occurrences.first()
        with self.assertRaises(ValidationError):
            Notification.objects.create(user=self.other, occurrence=occ, channel="IN_APP", offset_days=0, title="x", message="y")

    def test_duplicate_slot_rejected_by_database(self):
        occ = self.commitment.occurrences.first()
        Notification.objects.create(user=self.user, occurrence=occ, channel="IN_APP", offset_days=0, title="x", message="y")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Notification.objects.create(user=self.user, occurrence=occ, channel="IN_APP", offset_days=0, title="x", message="y")


class CommandTests(TestCase):
    def test_command_creates_reminders_once_and_logs_the_run(self):
        user = make_user("a@example.com")
        today = timezone.localdate()
        make_commitment(user, today=today, title="Bill", start_date=today, due_day=today.day)
        call_command("process_reminders", stdout=io.StringIO())
        self.assertEqual(Notification.objects.filter(user=user).count(), 1)
        call_command("process_reminders", stdout=io.StringIO())
        self.assertEqual(Notification.objects.filter(user=user).count(), 1)
        run = ReminderRun.objects.filter(source="COMMAND").first()
        self.assertIsNotNone(run)


class ReminderViewTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user, self.other = make_user("a@example.com"), make_user("b@example.com")
        self.client.force_login(self.user)
        self.bill = make_commitment(self.user, today=self.today, title="Electricity", category="UTILITY",
                                    amount=Decimal("1200"), start_date=self.today, due_day=self.today.day)
        self.occ = self.bill.occurrences.get(due_date=self.today)
        process_user(self.user)
        theirs = make_commitment(self.other, today=self.today, title="Secret", start_date=self.today, due_day=self.today.day)
        process_user(self.other)
        self.theirs = theirs

    def test_list_and_bell_show_only_own_notifications(self):
        response = self.client.get(reverse("reminders:notifications"))
        self.assertContains(response, "Electricity is due today")
        self.assertNotContains(response, "Secret")
        self.assertEqual(self.client.get(reverse("reports:dashboard")).context["pf_unread"], 1)

    def test_open_marks_read(self):
        note = Notification.objects.get(user=self.user)
        response = self.client.post(reverse("reminders:notification_open", args=[note.pk]))
        self.assertRedirects(response, reverse("payments:occurrence_detail", args=[self.occ.pk]))
        note.refresh_from_db()
        self.assertIsNotNone(note.read_at)

    def test_other_users_notification_is_404(self):
        note = Notification.objects.get(user=self.other)
        self.assertEqual(self.client.post(reverse("reminders:notification_open", args=[note.pk])).status_code, 404)

    def test_mark_all_read(self):
        self.client.post(reverse("reminders:notifications_read_all"))
        self.assertFalse(Notification.objects.filter(user=self.user, read_at__isnull=True).exists())
        self.assertTrue(Notification.objects.filter(user=self.other, read_at__isnull=True).exists())

    def test_popup_snooze_keeps_due_date(self):
        response = self.client.post(reverse("reminders:snooze", args=[self.occ.pk]), {"when": "1h", "next": "/"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.occ.refresh_from_db()
        self.assertGreater(self.occ.snoozed_until, timezone.now())
        self.assertEqual(self.occ.due_date, self.today)

    def test_snooze_rejects_other_users_and_external_redirects(self):
        other_occ = self.theirs.occurrences.get(due_date=self.today)
        self.assertEqual(self.client.post(reverse("reminders:snooze", args=[other_occ.pk]), {"when": "1h"}).status_code, 404)
        response = self.client.post(reverse("reminders:snooze", args=[self.occ.pk]), {"when": "1h", "next": "https://evil.example/"})
        self.assertEqual(response["Location"], reverse("reports:dashboard"))

    def test_settings_page_and_profile_update(self):
        self.assertEqual(self.client.get(reverse("reminders:settings")).status_code, 200)
        response = self.client.post(reverse("reminders:settings_profile"), {"full_name": "New Name", "language": "te"})
        self.assertRedirects(response, reverse("reminders:settings"), fetch_redirect_response=False)
        self.assertEqual(response.cookies["django_language"].value, "te")
        self.user.refresh_from_db()
        self.assertEqual((self.user.first_name, self.user.profile.language), ("New Name", "te"))

    def test_default_rules_validation_and_saving(self):
        url = reverse("reminders:settings_reminders")
        base = {"remind_on_due_day": "on", "overdue_first_day": "1", "overdue_repeat_days": "3", "in_app": "on"}
        self.assertEqual(self.client.post(url, {**base, "days_before": "x"}).status_code, 200)
        self.assertEqual(self.client.post(url, {**base, "days_before": "40"}).status_code, 200)
        self.assertFalse(ReminderSetting.objects.filter(user=self.user).exists())
        self.client.post(url, {**base, "days_before": "2, 5, 5"})
        self.assertEqual(ReminderSetting.objects.get(user=self.user).days_before, [5, 2])

    def test_email_channel_needs_an_email_address(self):
        Profile.objects.filter(user=self.user).update(email_normalized=None, mobile="+919876543211")
        self.user.email = ""
        self.user.save()
        response = self.client.post(reverse("reminders:settings_reminders"), {
            "days_before": "3", "overdue_first_day": "1", "overdue_repeat_days": "3", "in_app": "on", "email": "on"})
        self.assertContains(response, "Add an email address")
        self.assertFalse(ReminderSetting.objects.filter(user=self.user).exists())

    def test_per_payment_rules_and_isolation(self):
        url = reverse("reminders:commitment_reminders", args=[self.bill.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {"days_before": "2", "overdue_first_day": "2", "overdue_repeat_days": "4", "in_app": "on"})
        self.assertEqual(ReminderSetting.objects.get(commitment=self.bill).overdue_first_day, 2)
        self.client.post(reverse("reminders:commitment_reminders_reset", args=[self.bill.pk]))
        self.assertFalse(ReminderSetting.objects.filter(commitment=self.bill).exists())
        self.assertEqual(self.client.get(reverse("reminders:commitment_reminders", args=[self.theirs.pk])).status_code, 404)

    def test_process_now_button(self):
        response = self.client.post(reverse("reminders:process_now"))
        self.assertRedirects(response, reverse("reminders:settings"))
        self.assertTrue(ReminderRun.objects.filter(user=self.user, source="MANUAL").exists())

    def test_login_required(self):
        self.client.logout()
        for name in ("notifications", "settings"):
            self.assertEqual(self.client.get(reverse(f"reminders:{name}")).status_code, 302)
