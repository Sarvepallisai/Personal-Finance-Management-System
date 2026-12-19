from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from core.i18n_tools import extract_messages, problems
from payments.testutils import make_user


class SecurityTests(TestCase):
    def test_signed_in_pages_are_not_cached(self):
        self.client.force_login(make_user("a@example.com"))
        response = self.client.get(reverse("reports:dashboard"))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("camera=()", response["Permissions-Policy"])

    def test_login_page_is_not_cached_and_has_header_policy(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertIn("no-store", response.get("Cache-Control", ""))
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    def test_hosts_are_local_by_default(self):
        self.assertEqual(settings.X_FRAME_OPTIONS, "DENY")
        self.assertIn("localhost", settings.ALLOWED_HOSTS)
        self.assertNotIn("*", settings.ALLOWED_HOSTS)


class CompleteTranslationTests(SimpleTestCase):
    def test_every_string_in_code_is_translated_into_telugu_and_hindi(self):
        self.assertEqual(problems(settings.BASE_DIR), [])

    def test_extractor_finds_a_realistic_number_of_strings(self):
        self.assertGreater(len(extract_messages(settings.BASE_DIR)), 350)

    def test_new_pages_render_in_each_language(self):
        for lang, word in (("te", "క్యాలెండర్"), ("hi", "कैलेंडर")):
            with translation.override(lang):
                self.assertEqual(translation.gettext("Calendar"), word)
                self.assertNotEqual(translation.gettext("Insights"), "Insights")
                self.assertNotEqual(translation.gettext("Delete my account"), "Delete my account")


class TranslatedPagesTests(TestCase):
    def test_pages_have_no_english_leftovers_for_key_labels(self):
        self.client.force_login(make_user("a@example.com"))
        for lang, label in (("hi", "मुख्य बातें"), ("te", "ముఖ్యాంశాలు")):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = lang
            response = self.client.get(reverse("reports:dashboard"))
            self.assertContains(response, label)
            self.assertNotContains(response, "Insights will appear")
