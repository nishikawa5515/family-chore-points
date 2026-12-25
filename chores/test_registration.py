import re
from datetime import timedelta
from smtplib import SMTPException
from unittest.mock import patch
from urllib.parse import urlsplit

from django.core import mail
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .accounts import issue_invitation
from .test_mfa import email_login
from .models import Household, Invitation, Member


@override_settings(INVITE_EMAIL_ENABLED=True)
class RegistrationTests(TestCase):
    data = {"name": "保護者", "new_password1": "A-strong-demo-password-493",
            "new_password2": "A-strong-demo-password-493"}

    @classmethod
    def setUpTestData(cls):
        cls.household = Household.objects.create(code="registration")

    def mailed_path(self):
        return urlsplit(re.search(r"https?://\S+", mail.outbox[-1].body)[0]).path

    def test_parent_and_child_require_mailbox_proof(self):
        parent_url = issue_invitation("Parent@example.org", Member.Role.PARENT, self.household)
        response = self.client.post(parent_url, self.data)
        self.assertFalse(Member.objects.exists())
        confirm = self.mailed_path()
        self.assertNotContains(response, confirm)
        self.assertEqual(mail.outbox[-1].to, ["parent@example.org"])
        self.assertEqual(self.client.get(confirm).status_code, 200)
        self.assertFalse(Member.objects.exists())
        self.assertRedirects(self.client.post(confirm, self.data), reverse("login"))
        first_form = self.client.get(reverse("login")).context["form"]
        self.assertEqual(first_form["username"].value(), "parent@example.org")
        self.assertEqual(first_form["method"].value(), "email")
        self.assertEqual(self.client.get(confirm).status_code, 404)
        self.assertEqual(self.client.get(parent_url).status_code, 404)
        email_login(self, Member.objects.get(email="parent@example.org"))
        self.assertContains(self.client.get("/"), "子どもを招待")
        response = self.client.post(reverse("invite_child"), {"email": "Child@example.org"}, follow=True)
        child_url = self.mailed_path()
        self.assertNotContains(response, child_url)
        self.assertEqual(mail.outbox[-1].to, ["child@example.org"])
        self.client.logout()
        self.client.post(child_url, {**self.data, "name": "そら", "role": "parent"})
        child = Member.objects.get(household=self.household, email="child@example.org")
        self.assertEqual(child.household, self.household)
        self.assertEqual(child.role, Member.Role.CHILD)
        self.assertEqual(child.verified_email, child.email)
        email_login(self, child)
        self.assertEqual(self.client.get(reverse("invite_child")).status_code, 403)

    def test_parent_receipt_does_not_reissue_or_disclose_account_status(self):
        parent = Member.objects.create_user("parent", household=self.household, role="parent",
                                            email="parent@example.org", verified_email="parent@example.org")
        self.client.force_login(parent)
        url, receipt = reverse("invite_child"), reverse("invite_next")
        self.assertRedirects(self.client.get(receipt), url)
        self.assertRedirects(self.client.post(url, {"email": "new@example.org"}), receipt)
        response = self.client.get(receipt)
        self.assertContains(response, "次はお子さんの端末で")
        self.assertContains(response, "new@example.org")
        self.assertNotContains(response, self.mailed_path())
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertRedirects(self.client.post(url, {"email": parent.email}), receipt)
        self.assertContains(self.client.get(receipt), "次はお子さんの端末で")
        self.assertEqual(len(mail.outbox), 1)
        child = Member.objects.create_user("child", household=self.household)
        self.client.force_login(child)
        self.assertEqual(self.client.get(receipt).status_code, 403)

    def test_only_registered_email_can_log_in(self):
        password = self.data["new_password1"]
        member = Member.objects.create_user("legacy@example.org", password=password,
                                           household=self.household, email="actual@example.org", first_name="そら")
        url = reverse("login")
        self.assertContains(self.client.get(url), 'type="email"')
        for identifier in (member.first_name, member.username, "missing@example.org"):
            self.client.post(url, {"username": identifier, "method": "email"})
            self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(len(mail.outbox), 0)
        email_login(self, Member.objects.get(pk=member.pk))
        self.assertEqual(self.client.session["_auth_user_id"], str(member.pk))

    def test_email_is_unique_but_display_name_can_repeat(self):
        Member.objects.create_user("one", household=self.household, email="hello@example.org", first_name="そら")
        Member.objects.create_user("two", household=self.household, email="other@example.org", first_name="そら")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Member.objects.create_user("three", household=self.household, email="HELLO@example.org")

    def test_resend_limits_and_expiry(self):
        path = issue_invitation("child@example.org", Member.Role.CHILD, self.household)
        self.client.post(path)
        first = self.mailed_path()
        self.client.post(path)
        self.assertEqual(len(mail.outbox), 1)
        Invitation.objects.update(verification_sent_at=timezone.now() - timedelta(minutes=2))
        self.client.post(path)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(self.client.get(first).status_code, 404)
        with patch("django.core.signing.time.time", return_value=timezone.now().timestamp() + 1900):
            self.assertEqual(self.client.get(self.mailed_path()).status_code, 404)
        issue_invitation("child@example.org", Member.Role.CHILD, self.household)
        self.assertEqual(self.client.get(self.mailed_path()).status_code, 404)
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_send_failure_can_retry(self):
        path = issue_invitation("child@example.org", Member.Role.CHILD, self.household)
        with patch("chores.accounts.send_mail", side_effect=SMTPException()):
            self.client.post(path)
        self.assertIsNone(Invitation.objects.get().verification_sent_at)
        self.assertFalse(Member.objects.exists())
        self.client.post(path)
        self.assertEqual(len(mail.outbox), 1)

    def test_existing_account_verifies_once(self):
        member = Member.objects.create_user("old", household=self.household, email="old@example.org", role=Member.Role.PARENT)
        self.client.force_login(member)
        self.assertRedirects(self.client.get("/"), reverse("check_account_email"))
        self.assertRedirects(self.client.post(reverse("invite_child"), {"email": "x@example.org"}),
                             reverse("check_account_email"))
        self.client.post(reverse("check_account_email"))
        path = self.mailed_path()
        self.assertEqual(self.client.get(path).status_code, 200)
        member.refresh_from_db()
        self.assertTrue(member.needs_email_check)
        self.client.post(path)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.post(path).status_code, 404)
        member.refresh_from_db()
        self.assertFalse(member.needs_email_check)

    @override_settings(INVITE_EMAIL_ENABLED=False)
    def test_no_email_no_new_account(self):
        path = issue_invitation("child@example.org", Member.Role.CHILD, self.household)
        self.assertContains(self.client.post(path, self.data), "メール送信の設定を準備中")
        self.assertFalse(Member.objects.exists())
