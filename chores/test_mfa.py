import re
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlsplit

import pyotp
from cryptography.fernet import Fernet
from django.conf import settings
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .accounts import issue_invitation
from .models import Household, Member, ParentAuthenticator


def enroll_and_login(case, parent, password):
    login_url = reverse("login")
    challenge = reverse("second_factor")
    creds = {"username": parent.email, "password": password, "remember": "on"}
    case.assertRedirects(case.client.post(login_url, creds), challenge, fetch_redirect_response=False)
    case.assertNotIn("_auth_user_id", case.client.session)
    case.assertEqual(case.client.get("/").status_code, 302)
    case.assertContains(case.client.get(challenge), "確認メールを送る")
    case.client.post(challenge, {"send_mail": "1"})
    link = urlsplit(re.search(r"https?://\S+", mail.outbox[-1].body)[0]).path
    case.client.post(link)
    setup = case.client.get(challenge)
    case.assertContains(setup, "認証アプリを登録")
    case.assertContains(setup, "<svg")
    secret = setup.context["secret"]
    now = timezone.now()
    with patch.object(timezone, "now", return_value=now):
        case.assertEqual(case.client.post(challenge, {"code": pyotp.TOTP(secret).at(now)}).status_code, 302)
        case.assertContains(case.client.get("/"), "子どもを招待")
        case.assertFalse(case.client.session.get_expire_at_browser_close())
        case.assertAlmostEqual(case.client.session.get_expiry_age(), 30 * 86400, delta=5)
        device = ParentAuthenticator.objects.get(member=parent)
        case.assertNotIn(secret.encode(), bytes(device.secret))
        case.client.post(reverse("logout"))
        case.client.post(login_url, {**creds, "remember": ""})
        case.assertNotContains(case.client.get(challenge), secret)
        case.assertContains(case.client.post(challenge, {"code": pyotp.TOTP(secret).at(now)}), "使用済み")
        case.assertNotIn("_auth_user_id", case.client.session)
    later = now + timedelta(seconds=35)
    with patch.object(timezone, "now", return_value=later):
        result = case.client.post(challenge, {"code": pyotp.TOTP(secret).at(later)})
        case.assertEqual(result.status_code, 302)
        case.assertTrue(case.client.session.get_expire_at_browser_close())
        case.assertFalse(result.cookies[settings.SESSION_COOKIE_NAME]["max-age"])
        case.assertContains(case.client.get("/"), "子どもを招待")


@override_settings(PARENT_MFA_REQUIRED=True, MFA_ENCRYPTION_KEY=Fernet.generate_key(), INVITE_EMAIL_ENABLED=True)
class ParentMFATests(TestCase):
    password = "example-password-for-test-723"

    @classmethod
    def setUpTestData(cls):
        family = Household.objects.create(code="mfa-tests")
        cls.parent = Member.objects.create_user("parent", household=family, email="parent@example.test",
                                                verified_email="parent@example.test", role="parent", password=cls.password)
        cls.child = Member.objects.create_user("child", household=family, email="child@example.test",
                                               verified_email="child@example.test", password=cls.password)

    def test_parent_enrollment_login_and_replay(self):
        enroll_and_login(self, self.parent, self.password)

    def test_invited_parent_registers_and_enrolls_on_the_same_phone(self):
        family = Household.objects.create(code="onboarding")
        path = issue_invitation("phone@example.test", Member.Role.PARENT, family)
        self.client.post(path)
        mailbox_link = urlsplit(re.search(r"https?://\S+", mail.outbox[-1].body)[0]).path
        self.client.post(mailbox_link, {"name": "親", "new_password1": self.password, "new_password2": self.password})
        self.client.post(reverse("login"), {"username": "phone@example.test", "password": self.password})
        setup = self.client.get(reverse("second_factor"))
        self.assertContains(setup, "このスマホで手入力する")
        self.assertEqual(len(mail.outbox), 1)
        otp = pyotp.TOTP(setup.context["secret"])
        self.client.post(reverse("second_factor"), {"code": otp.now()})
        self.assertContains(self.client.get("/"), "子どもを招待")

    def test_old_session_and_expired_challenge(self):
        self.client.force_login(self.parent)
        self.assertRedirects(self.client.get(reverse("invite_child")), reverse("login"))
        self.client.post(reverse("login"), {"username": self.parent.email, "password": self.password})
        later = timezone.now() + timedelta(minutes=11)
        with patch.object(timezone, "now", return_value=later):
            self.assertRedirects(self.client.get(reverse("second_factor")), reverse("login"))

    def test_failed_codes_are_throttled_across_logins(self):
        secret = pyotp.random_base32()
        device = ParentAuthenticator.objects.create(member=self.parent, secret=Fernet(settings.MFA_ENCRYPTION_KEY).encrypt(secret.encode()))
        creds = {"username": self.parent.email, "password": self.password}
        self.client.post(reverse("login"), creds)
        now = timezone.now()
        valid = {pyotp.TOTP(secret).at(now+timedelta(seconds=i)) for i in (-30,0,30)}
        invalid = next(f"{n:06d}" for n in range(4) if f"{n:06d}" not in valid)
        with patch.object(timezone, "now", return_value=now):
            for _ in range(5):
                self.client.post(reverse("second_factor"), {"code": invalid})
            self.client.post(reverse("login"), creds)
            self.assertContains(self.client.post(reverse("second_factor"), {"code": pyotp.TOTP(secret).at(now)}), "しばらく")
            self.assertNotIn("_auth_user_id", self.client.session)
        device.refresh_from_db()
        self.assertIsNotNone(device.blocked_until)

    def test_child_can_remember_without_parent_challenge(self):
        self.client.post(reverse("login"), {"username": self.child.email, "password": self.password, "remember": "on"})
        self.assertContains(self.client.get("/"), "お手伝いを報告")
        self.assertFalse(self.client.session.get_expire_at_browser_close())
