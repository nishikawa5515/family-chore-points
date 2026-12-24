import re
from datetime import timedelta
from unittest.mock import patch

import pyotp
from cryptography.fernet import Fernet
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Household, MailChallenge, Member


def mailed_code():
    return re.search(r"\b[0-9]{6}\b", mail.outbox[-1].body)[0]


def email_login(case, member, remember=False):
    case.assertEqual(case.client.post(reverse("login"), {"username": member.email, "method": "email",
                     "remember": "on" if remember else ""}).status_code, 302)
    case.assertNotIn("_auth_user_id", case.client.session)
    case.assertEqual(mail.outbox[-1].to, [member.email])
    response = case.client.post(reverse("second_factor"), {"code": mailed_code()})
    case.assertEqual(response.status_code, 302)
    return response


def enroll_and_login(case, member):
    case.assertRedirects(email_login(case, member, remember=True), reverse("security"))
    case.assertFalse(case.client.session.get_expire_at_browser_close())
    setup = case.client.post(reverse("security"), {"action": "setup"})
    case.assertContains(setup, "このスマホで手入力する")
    secret = setup.context["secret"]
    now = timezone.now()
    with patch.object(timezone, "now", return_value=now):
        code = pyotp.TOTP(secret).at(now)
        case.assertRedirects(case.client.post(reverse("security"), {"code": code}), reverse("security"))
        case.client.post(reverse("logout"))
        case.client.post(reverse("login"), {"username": member.email, "method": "app"})
        case.assertEqual(case.client.post(reverse("second_factor"), {"code": code}).status_code, 200)
    with patch.object(timezone, "now", return_value=now + timedelta(seconds=31)):
        code = pyotp.TOTP(secret).at(timezone.now())
        case.assertRedirects(case.client.post(reverse("second_factor"), {"code": code}), reverse("home"))
        case.assertTrue(case.client.session.get_expire_at_browser_close())
    return secret


@override_settings(MFA_ENCRYPTION_KEY=Fernet.generate_key(), INVITE_EMAIL_ENABLED=True)
class AccountLoginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        family = Household.objects.create(code="mfa-tests")
        cls.parent = Member.objects.create_user("parent", email="parent@example.test", household=family, role="parent")
        cls.child = Member.objects.create_user("child", email="child@example.test", household=family)

    def test_login_choices_and_single_use_app(self):
        enroll_and_login(self, self.parent)
        self.assertContains(self.client.get("/"), "子どもを招待")

    def test_child_factors_do_not_open_parent_routes(self):
        self.assertRedirects(self.client.post(reverse("second_factor"), {"code": "123456"}), reverse("login"))
        secret = enroll_and_login(self, self.child)
        self.assertContains(self.client.get("/"), "お手伝いを報告")
        for url in ("invite_child", "new_chore"):
            self.assertEqual(self.client.get(reverse(url)).status_code, 403)
        self.assertEqual(self.client.post(reverse("family_modes"), {"member": self.parent.pk}).status_code, 403)
        self.client.logout()
        self.client.post(reverse("login"), {"username": self.parent.email, "method": "app"})
        self.client.post(reverse("second_factor"), {"code": pyotp.TOTP(secret).at(timezone.now())})
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_email_expiry_wrong_browser_and_lockout(self):
        url = reverse("login")
        check = reverse("second_factor")
        data = {"username": self.parent.email, "method": "email"}
        self.client.post(url, data)
        code = mailed_code()
        other = Client()
        other.post(url, data)
        other.post(check, {"code": code})
        self.assertNotIn("_auth_user_id", other.session)
        self.assertEqual(len(mail.outbox), 1)
        with patch.object(timezone, "now", return_value=timezone.now() + timedelta(minutes=6)):
            self.client.post(check, {"code": code})
            self.assertNotIn("_auth_user_id", self.client.session)
            self.client.post(check, {"resend": "1"})
            for _ in range(5):
                wrong = "000000" if mailed_code() != "000000" else "000001"
                self.client.post(check, {"code": wrong})
            self.client.post(check, {"code": mailed_code()})
            self.assertNotIn("_auth_user_id", self.client.session)
            self.assertIsNotNone(MailChallenge.objects.get(member=self.parent).blocked_until)

    def test_enabling_two_steps_requires_both(self):
        secret = enroll_and_login(self, self.parent)
        self.client.post(reverse("security"), {"action": "policy", "both": "on"})
        now = timezone.now() + timedelta(minutes=2)
        with patch.object(timezone, "now", return_value=now):
            email_login(self, self.parent)
            self.assertNotIn("_auth_user_id", self.client.session)
            self.client.post(reverse("second_factor"), {"code": pyotp.TOTP(secret).at(timezone.now())})
            self.assertContains(self.client.get("/"), "子どもを招待")

    def test_password_and_unknown_email_cannot_login(self):
        url = reverse("login")
        self.assertNotContains(self.client.get(url), 'type="password"')
        self.client.post(url, {"username": self.child.email, "password": "old password"})
        self.assertNotIn("_auth_user_id", self.client.session)
        self.client.post(url, {"username": "missing@example.test", "method": "email"})
        self.assertEqual(len(mail.outbox), 0)
        self.client.post(reverse("second_factor"), {"code": "123456"})
        self.assertNotIn("_auth_user_id", self.client.session)
