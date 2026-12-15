
import gettext as gettext_module
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import translation


class TranslationTests(SimpleTestCase):
    def test_catalogs_are_compiled_and_loaded(self):
        for lang in ("te", "hi"):
            with translation.override(lang):
                for text in ("Home", "Sign in", "Payment timeline"):
                    self.assertNotEqual(translation.gettext(text), text, (lang, text))

    def test_notification_text_keeps_placeholders(self):
        with translation.override("hi"):
            text = translation.gettext("%(title)s is due in %(days)s days") % {"title": "किराया", "days": 3}
        self.assertIn("किराया", text)
        self.assertIn("3", text)

    def test_compiled_files_exist_and_are_valid(self):
        for lang in ("te", "hi"):
            path = Path(settings.BASE_DIR) / "locale" / lang / "LC_MESSAGES" / "django.mo"
            with path.open("rb") as handle:
                catalog = gettext_module.GNUTranslations(handle)
            self.assertEqual(catalog.gettext("Home") != "Home", True)


class LanguagePageTests(TestCase):
    def test_login_page_in_hindi_and_telugu(self):
        for lang, word in (("hi", "साइन इन"), ("te", "సైన్ ఇన్")):
            response = self.client.get(reverse("accounts:login"), HTTP_ACCEPT_LANGUAGE=lang)
            self.assertContains(response, f'lang="{lang}"')
            self.assertContains(response, word)
            self.assertNotContains(response, "Welcome back")

    def test_english_is_the_default(self):
        self.assertContains(self.client.get(reverse("accounts:login")), "Welcome back")
