import io
from datetime import date, datetime
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from payments.testutils import make_commitment, make_user

from .models import Notification, ReminderRun
from .services import SNOOZE_SLOT_BASE, process_user


def at(y, m, d, h=10):
    return timezone.make_aware(datetime(y, m, d, h, 0))


class SnoozeReturnTests(TestCase):
    def setUp(self):
        self.user = make_user("a@example.com")
        rent = make_commitment(self.user, today=date(2025, 6, 1), title="Rent", start_date=date(2025, 6, 20), due_day=20,
                               amount=Decimal("10000"))
        self.occ = rent.occurrences.get(due_date=date(2025, 6, 20))

    def test_reminder_returns_once_after_each_snooze_and_due_date_never_moves(self):
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 10)), 1)
        Notification.objects.update(created_at=at(2025, 6, 20, 10))
        self.occ.snoozed_until, self.occ.snooze_count = at(2025, 6, 20, 12), 1
        self.occ.save()
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 11)), 0)   # still snoozed
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 13)), 1)   # snooze ended: back again
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 14)), 0)   # only once
        self.assertEqual(sorted(Notification.objects.values_list("offset_days", flat=True)), [0, SNOOZE_SLOT_BASE + 1])
        self.assertIn("due today", Notification.objects.get(offset_days=SNOOZE_SLOT_BASE + 1).title)
        self.occ.refresh_from_db()
        self.assertEqual(self.occ.due_date, date(2025, 6, 20))
        # a second snooze brings it back one more time
        self.occ.snoozed_until, self.occ.snooze_count = at(2025, 6, 20, 16), 2
        self.occ.save()
        Notification.objects.update(created_at=at(2025, 6, 20, 13))
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 17)), 1)

    def test_no_extra_reminder_when_a_fresh_slot_arrives_after_the_snooze(self):
        self.assertEqual(process_user(self.user, now=at(2025, 6, 20, 10)), 1)
        Notification.objects.update(created_at=at(2025, 6, 20, 10))
        self.occ.snoozed_until, self.occ.snooze_count = at(2025, 6, 20, 12), 1
        self.occ.save()
        # next day a normal "was due yesterday" slot is created; it already counts as the reminder
        self.assertEqual(process_user(self.user, now=at(2025, 6, 21, 9)), 1)
        self.assertEqual(process_user(self.user, now=at(2025, 6, 21, 10)), 0)
        self.assertEqual(Notification.objects.count(), 2)


class RunLogTests(TestCase):
    def test_command_logs_one_global_run_and_no_per_user_rows(self):
        user = make_user("a@example.com")
        today = timezone.localdate()
        make_commitment(user, today=today, title="Bill", start_date=today, due_day=today.day)
        call_command("process_reminders", stdout=io.StringIO())
        self.assertEqual(ReminderRun.objects.filter(source="COMMAND", user__isnull=True).count(), 1)
        self.assertFalse(ReminderRun.objects.filter(user=user).exists())


class SnoozeViewTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.user, self.other = make_user("a@example.com"), make_user("b@example.com")
        self.client.force_login(self.user)
        self.occ = make_commitment(self.user, today=self.today, start_date=self.today, due_day=self.today.day).occurrences.get(due_date=self.today)
        self.theirs = make_commitment(self.other, today=self.today, start_date=self.today, due_day=self.today.day).occurrences.get(due_date=self.today)

    def test_invalid_choice_changes_nothing_and_foreign_payment_is_404_even_when_invalid(self):
        response = self.client.post(reverse("reminders:snooze", args=[self.occ.pk]), {"when": "bogus"})
        self.assertEqual(response.status_code, 302)
        self.occ.refresh_from_db()
        self.assertIsNone(self.occ.snoozed_until)
        self.assertEqual(self.client.post(reverse("reminders:snooze", args=[self.theirs.pk]), {"when": "bogus"}).status_code, 404)

    def test_valid_snooze_counts(self):
        self.client.post(reverse("reminders:snooze", args=[self.occ.pk]), {"when": "3h"})
        self.occ.refresh_from_db()
        self.assertEqual(self.occ.snooze_count, 1)


class ChannelTabTests(TestCase):
    def test_email_and_sms_tabs_list_only_own_messages(self):
        today = timezone.localdate()
        user, other = make_user("a@example.com"), make_user("b@example.com")
        occ = make_commitment(user, today=today, start_date=today, due_day=today.day).occurrences.get(due_date=today)
        theirs = make_commitment(other, today=today, start_date=today, due_day=today.day).occurrences.get(due_date=today)
        Notification.objects.create(user=user, occurrence=occ, channel="EMAIL", offset_days=0, title="Mine by email", message="m")
        Notification.objects.create(user=other, occurrence=theirs, channel="EMAIL", offset_days=0, title="Theirs by email", message="m")
        self.client.force_login(user)
        url = reverse("reminders:notifications")
        response = self.client.get(url, {"channel": "EMAIL"})
        self.assertContains(response, "Mine by email")
        self.assertNotContains(response, "Theirs by email")
        self.assertContains(response, "Nothing was sent over the internet")
        self.assertEqual(self.client.get(url, {"channel": "bogus"}).context["channel"], "IN_APP")
