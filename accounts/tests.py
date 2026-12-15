import contextlib
import io
import re
import tempfile
import uuid
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from .identifiers import normalize_email, normalize_mobile, parse_identifier
from .models import Profile

User = get_user_model()
GOOD_PW = "Sunrise#Lake47"
NEW_PW = "Harvest#Moon92"


def make_user(name="Asha Rao", email=None, mobile=None, password=GOOD_PW, **profile_kwargs):
    user = User.objects.create_user(
        username=uuid.uuid4().hex, password=password, first_name=name, email=email or "",
    )
    Profile.objects.create(user=user, email_normalized=email, mobile=mobile, **profile_kwargs)
    return user


class IdentifierTests(TestCase):
    def test_email_is_trimmed_and_lowercased(self):
        self.assertEqual(normalize_email("  Asha.Rao@Example.COM "), "asha.rao@example.com")

    def test_blank_values_become_none(self):
        self.assertIsNone(normalize_email("   "))
        self.assertIsNone(normalize_mobile(""))

    def test_invalid_email_rejected(self):
        with self.assertRaises(ValidationError):
            normalize_email("not-an-email")

    def test_valid_mobile_formats_normalize_the_same(self):
        for raw in ["9876543210", "98765 43210", "+91 98765-43210", "919876543210",
                    "09876543210", "+919876543210", "(98765) 43210"]:
            self.assertEqual(normalize_mobile(raw), "+919876543210", raw)

    def test_invalid_mobiles_rejected(self):
        for raw in ["12345", "5876543210", "+14155552671", "98765432101", "abcdefghij", "९८७६५४३२१०"]:
            with self.assertRaises(ValidationError, msg=raw):
                normalize_mobile(raw)

    def test_parse_identifier(self):
        self.assertEqual(parse_identifier("A@B.com"), ("email", "a@b.com"))
        self.assertEqual(parse_identifier("98765 43210"), ("mobile", "+919876543210"))
        with self.assertRaises(ValidationError):
            parse_identifier("  ")


class ProfileModelTests(TestCase):
    def test_values_are_normalized_on_save(self):
        user = make_user(email="Asha@Example.com", mobile="98765 43210")
        profile = Profile.objects.get(user=user)
        self.assertEqual(profile.email_normalized, "asha@example.com")
        self.assertEqual(profile.mobile, "+919876543210")

    def test_blank_values_are_stored_as_null(self):
        user = make_user(email="a@example.com", mobile="")
        self.assertIsNone(Profile.objects.get(user=user).mobile)

    def test_profile_needs_email_or_mobile(self):
        user = User.objects.create_user(username=uuid.uuid4().hex, password=GOOD_PW)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Profile.objects.create(user=user)

    def test_duplicate_email_rejected_even_with_different_case(self):
        make_user(email="a@example.com")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_user(email="A@EXAMPLE.com")

    def test_duplicate_mobile_rejected_even_with_different_format(self):
        make_user(mobile="9876543210")
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_user(mobile="+91 98765 43210")

    def test_many_profiles_may_have_no_mobile(self):
        make_user(email="a@example.com")
        make_user(email="b@example.com")
        self.assertEqual(Profile.objects.filter(mobile__isnull=True).count(), 2)


class RegistrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse("accounts:register")

    def payload(self, **overrides):
        data = {"full_name": "Asha Rao", "email": "Asha@Example.com", "mobile": "",
                "password1": GOOD_PW, "password2": GOOD_PW}
        data.update(overrides)
        return data

    def test_page_has_two_password_toggles(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-pw-toggle", count=2)

    def test_register_with_email_only_signs_in(self):
        response = self.client.post(self.url, self.payload())
        self.assertRedirects(response, reverse("reports:dashboard"))
        profile = Profile.objects.get()
        self.assertEqual(profile.email_normalized, "asha@example.com")
        self.assertIsNone(profile.mobile)
        user = profile.user
        self.assertEqual(user.first_name, "Asha Rao")
        self.assertNotEqual(user.password, GOOD_PW)
        self.assertTrue(user.check_password(GOOD_PW))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_register_with_mobile_only(self):
        self.client.post(self.url, self.payload(email="", mobile="98765 43210"))
        profile = Profile.objects.get()
        self.assertEqual(profile.mobile, "+919876543210")
        self.assertIsNone(profile.email_normalized)

    def test_register_with_both(self):
        self.client.post(self.url, self.payload(mobile="9876543210"))
        profile = Profile.objects.get()
        self.assertEqual(profile.email_normalized, "asha@example.com")
        self.assertEqual(profile.mobile, "+919876543210")

    def test_email_or_mobile_is_required(self):
        response = self.client.post(self.url, self.payload(email="", mobile=""))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter an email address or a mobile number")
        self.assertEqual(User.objects.count(), 0)

    def test_password_mismatch_rejected(self):
        response = self.client.post(self.url, self.payload(password2="Different#Pass11"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "The two passwords do not match")
        self.assertEqual(User.objects.count(), 0)

    @override_settings(AUTH_PASSWORD_VALIDATORS=[
        {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
        {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
        {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    ])
    def test_weak_password_rejected(self):
        response = self.client.post(self.url, self.payload(password1="12345678", password2="12345678"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(User.objects.count(), 0)

    def test_duplicate_email_rejected_case_insensitively(self):
        make_user(email="asha@example.com")
        response = self.client.post(self.url, self.payload(email="ASHA@EXAMPLE.COM"))
        self.assertContains(response, "already exists")
        self.assertEqual(User.objects.count(), 1)

    def test_duplicate_mobile_rejected_in_any_format(self):
        make_user(mobile="9876543210")
        response = self.client.post(self.url, self.payload(email="", mobile="+91 98765-43210"))
        self.assertContains(response, "already exists")
        self.assertEqual(User.objects.count(), 1)

    def test_invalid_mobile_rejected(self):
        response = self.client.post(self.url, self.payload(email="", mobile="12345"))
        self.assertContains(response, "valid 10-digit")
        self.assertEqual(User.objects.count(), 0)

    def test_current_language_is_saved_on_profile(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "te"
        self.client.post(self.url, self.payload())
        self.assertEqual(Profile.objects.get().language, "te")


class LoginTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse("accounts:login")
        self.user = make_user(email="asha@example.com", mobile="9876543210")
        self.dashboard = reverse("reports:dashboard")

    def attempt(self, identifier, password=GOOD_PW, **extra):
        return self.client.post(self.url, {"identifier": identifier, "password": password, **extra})

    def test_login_page_matches_design_basics(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Plan. Remind. Confirm.")
        self.assertContains(response, "data-pw-toggle")
        for code in ("en", "te", "hi"):
            self.assertContains(response, f'value="{code}"')

    def test_login_with_email_any_case_and_spacing(self):
        for identifier in ["asha@example.com", "ASHA@Example.com", "  asha@example.com  "]:
            response = self.attempt(identifier)
            self.assertRedirects(response, self.dashboard, msg_prefix=identifier)
            self.client.logout()

    def test_login_with_mobile_in_any_format(self):
        for identifier in ["9876543210", "+91 98765 43210", "09876543210"]:
            response = self.attempt(identifier)
            self.assertRedirects(response, self.dashboard, msg_prefix=identifier)
            self.client.logout()

    def test_wrong_password_and_unknown_user_share_one_message(self):
        wrong = self.attempt("asha@example.com", "Wrong#Pass123")
        unknown = self.attempt("nobody@example.com")
        for response in (wrong, unknown):
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "is incorrect")
            self.assertNotIn("_auth_user_id", self.client.session)

    def test_inactive_user_cannot_sign_in(self):
        self.user.is_active = False
        self.user.save()
        response = self.attempt("asha@example.com")
        self.assertContains(response, "is incorrect")

    def test_safe_next_is_followed(self):
        response = self.attempt("asha@example.com", next="/safe-page/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/safe-page/")

    def test_unsafe_next_is_ignored(self):
        response = self.attempt("asha@example.com", next="https://evil.example/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], self.dashboard)

    def test_signed_in_user_is_redirected_from_login(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.get(self.url), self.dashboard)

    def test_repeated_failures_are_throttled(self):
        for _ in range(5):
            self.attempt("asha@example.com", "Wrong#Pass123")
        response = self.attempt("asha@example.com")
        self.assertContains(response, "Too many failed attempts")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_success_resets_failure_counter(self):
        for _ in range(4):
            self.attempt("asha@example.com", "Wrong#Pass123")
        self.assertEqual(self.attempt("asha@example.com").status_code, 302)
        self.client.logout()
        for _ in range(4):
            self.attempt("asha@example.com", "Wrong#Pass123")
        self.assertEqual(self.attempt("asha@example.com").status_code, 302)

    def test_saved_language_is_applied_when_no_choice_made(self):
        self.user.profile.language = "te"
        self.user.profile.save()
        response = self.attempt("asha@example.com")
        self.assertEqual(response.cookies[settings.LANGUAGE_COOKIE_NAME].value, "te")

    def test_admin_login_by_username_still_works(self):
        User.objects.create_superuser("boss", "boss@example.com", GOOD_PW)
        self.assertTrue(self.client.login(username="boss", password=GOOD_PW))


class LogoutAndAccessTests(TestCase):
    def test_dashboard_requires_login(self):
        response = self.client.get(reverse("reports:dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(reverse("accounts:login")))

    def test_logout_requires_post(self):
        self.client.force_login(make_user(email="asha@example.com"))
        self.assertEqual(self.client.get(reverse("accounts:logout")).status_code, 405)
        response = self.client.post(reverse("accounts:logout"))
        self.assertRedirects(response, reverse("accounts:login"))
        self.assertNotIn("_auth_user_id", self.client.session)


class PasswordResetTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user(email="asha@example.com", mobile="9876543210")
        self.url = reverse("accounts:forgot_password")
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.sms_file = Path(tmp) / "sms.txt"
        self.enterContext(self.settings(SMS_LOG_FILE=self.sms_file))

    def test_email_reset_full_flow(self):
        response = self.client.post(self.url, {"identifier": "ASHA@example.com"})
        self.assertRedirects(response, reverse("accounts:forgot_password_sent"))
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["asha@example.com"])
        match = re.search(r"http://testserver(/accounts/reset/\S+)", message.body)
        self.assertIsNotNone(match)
        link = match.group(1)

        page = self.client.get(link, follow=True)
        self.assertTrue(page.context["validlink"])
        set_url = page.redirect_chain[-1][0]
        done = self.client.post(set_url, {"new_password1": NEW_PW, "new_password2": NEW_PW})
        self.assertRedirects(done, reverse("accounts:password_reset_complete"))

        self.assertTrue(self.client.login(username="asha@example.com", password=NEW_PW))
        self.client.logout()
        self.assertFalse(self.client.login(username="asha@example.com", password=GOOD_PW))
        self.assertFalse(self.client.get(link).context["validlink"])

    def test_unknown_email_gets_same_response_and_no_mail(self):
        response = self.client.post(self.url, {"identifier": "nobody@example.com"})
        self.assertRedirects(response, reverse("accounts:forgot_password_sent"))
        self.assertEqual(len(mail.outbox), 0)

    def test_invalid_identifier_gets_same_response(self):
        response = self.client.post(self.url, {"identifier": "abc"})
        self.assertRedirects(response, reverse("accounts:forgot_password_sent"))
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(self.sms_file.exists())

    def test_mobile_reset_writes_simulated_sms(self):
        with contextlib.redirect_stdout(io.StringIO()):
            response = self.client.post(self.url, {"identifier": "98765 43210"})
        self.assertRedirects(response, reverse("accounts:forgot_password_sent"))
        self.assertEqual(len(mail.outbox), 0)
        text = self.sms_file.read_text(encoding="utf-8")
        self.assertIn("+919876543210", text)
        self.assertIn("/accounts/reset/", text)

    def test_inactive_user_gets_nothing(self):
        self.user.is_active = False
        self.user.save()
        self.client.post(self.url, {"identifier": "asha@example.com"})
        self.assertEqual(len(mail.outbox), 0)


class LanguageTests(TestCase):
    def test_language_switch_sets_cookie(self):
        response = self.client.post(
            reverse("set_language"), {"language": "hi", "next": reverse("accounts:login")},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.cookies[settings.LANGUAGE_COOKIE_NAME].value, "hi")
