from datetime import date
from pathlib import Path
from unittest import skipUnless
from urllib.parse import urlsplit
from uuid import uuid4
import re

from cryptography.fernet import Fernet
from django.core import mail
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from .accounts import issue_invitation
from .db_scope import bind_household, set_local, verify_web_role
from .models import Chore, Household, Member, Report, Settlement


@skipUnless(connection.vendor == "postgresql", "PostgreSQL行レベルセキュリティを検証します。")
@override_settings(INVITE_EMAIL_ENABLED=True)
class WebRoleTests(TestCase):
    password = "Example-private-password-312"

    @classmethod
    def setUpTestData(cls):
        cls.home = Household.objects.create(code="rls-home")
        cls.other = Household.objects.create(code="rls-other")
        cls.parent = Member.objects.create_user("owner", email="owner@example.test", verified_email="owner@example.test",
                                               household=cls.home, role="parent", password=cls.password)
        cls.child = Member.objects.create_user("kid", email="kid@example.test", verified_email="kid@example.test",
                                              household=cls.home, password=cls.password)
        cls.foreign = Chore.objects.create(household=cls.other, name="別の家庭のお手伝い", points=5)
        cls.task = Chore.objects.create(household=cls.home, name="そうじ", points=10)
        cls.payment = Settlement.objects.create(child=cls.child, month=date(2025, 1, 1), amount=20)
        cls.link = issue_invitation("other@example.test", Member.Role.PARENT, cls.other)
        cls.role = "test_web_" + uuid4().hex
        grants = Path(__file__).resolve().parents[1] / "deploy" / "postgres-web-grants.sql"
        statements = "\n".join(line for line in grants.read_text().splitlines() if not line.startswith(("--", "\\")))
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE ROLE {cls.role} NOSUPERUSER NOBYPASSRLS")
            cursor.execute(f"GRANT {cls.role} TO CURRENT_USER")
            cursor.execute(statements.replace(':"web_role"', cls.role))

    def setUp(self):
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL ROLE {self.role}")

    def login(self, member):
        from .test_mfa import email_login
        email_login(self, member)
        self.assertEqual(self.client.get(reverse("home")).status_code, 200)

    @override_settings(MFA_ENCRYPTION_KEY=Fernet.generate_key())
    def test_parent_mfa_as_web_role(self):
        from .test_mfa import enroll_and_login
        enroll_and_login(self, self.parent)

    def test_unfiltered_reads_and_writes(self):
        verify_web_role()
        set_local("chores.household", None)
        self.assertFalse(Member.objects.exists())
        self.assertFalse(Chore.objects.exists())
        bind_household("member", self.parent.pk)
        set_local("chores.actor", self.parent.pk)
        self.assertEqual(list(Chore.objects.values_list("pk", flat=True)), [self.task.pk])
        self.assertEqual(Chore.objects.filter(pk=self.foreign.pk).update(points=900), 0)
        with self.assertRaises(DatabaseError), transaction.atomic():
            Chore.objects.create(household=self.other, points=1, name="invalid")
        with self.assertRaises(DatabaseError), transaction.atomic():
            Member.objects.filter(pk=self.child.pk).update(role="parent")

    def test_child_report_parent_approval_and_payment(self):
        self.login(self.child)
        self.assertEqual(self.client.post(reverse("report", args=[self.task.pk]),
                                         {"submission": uuid4()}).status_code, 302)
        self.assertEqual(self.client.post(reverse("logout")).status_code, 302)
        self.login(self.parent)
        self.assertContains(self.client.get("/"), "10 pt 承認")
        self.assertNotContains(self.client.get("/"), self.foreign.name)
        record = Report.objects.get()
        self.assertEqual(self.client.post(reverse("approve", args=[record.pk])).status_code, 302)
        self.assertEqual(self.client.get("/").context["balance"], 10)
        self.assertEqual(self.client.post(reverse("edit_chore", args=[self.task.pk]),
                                         {"name": "おそうじ", "active": "on", "points": 11}).status_code, 302)
        self.assertEqual(self.client.post(reverse("mark_paid", args=[self.payment.pk])).status_code, 302)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.paid_by_id, self.parent.pk)

    def test_signed_registration_and_invitations(self):
        self.assertEqual(self.client.post(self.link).status_code, 200)
        path = urlsplit(re.search(r"https?://\S+", mail.outbox[-1].body)[0]).path
        self.assertEqual(self.client.post(path, {"name": "親", "new_password1": self.password,
                                               "new_password2": self.password}).status_code, 302)
        self.login(self.parent)
        self.client.post(reverse("invite_child"), {"email": "other@example.test"})
        self.assertEqual(mail.outbox[-1].to, ["other@example.test"])
        self.client.post(reverse("invite_child"), {"email": "new@example.test"})
        self.assertEqual(mail.outbox[-1].to, ["new@example.test"])
        self.assertEqual(self.client.post(reverse("logout")).status_code, 302)
        path = urlsplit(re.search(r"https?://\S+", mail.outbox[-1].body)[0]).path
        self.assertEqual(self.client.post(path, {"name": "子", "new_password1": self.password,
                                               "new_password2": self.password}).status_code, 302)

    def test_self_signup_and_invited_parent_use_scoped_child_mode(self):
        from .test_family_modes import mailed_path
        self.client.post(reverse("signup"), {"email": "newparent@example.test"})
        from .test_mfa import mailed_code
        self.assertRedirects(self.client.post(reverse("signup_code"), {"name": "新しい家庭", "code": mailed_code()}), reverse("security"))
        self.client.post(reverse("logout"))
        bind_household("email", "newparent@example.test")
        guest = Member.objects.get(email="newparent@example.test")
        self.assertNotEqual(guest.household_id, self.home.pk)
        self.login(self.parent)
        self.client.post(reverse("invite_child"), {"email": guest.email})
        confirm = mailed_path()
        self.login(guest)
        self.assertContains(self.client.get(confirm), "子どもとして参加")
        self.assertRedirects(self.client.post(confirm), reverse("home"))
        child_pk = self.client.session["child_mode"]
        self.assertContains(self.client.get("/"), self.task.name)
        self.assertEqual(self.client.get(reverse("invite_child")).status_code, 403)
        self.assertEqual(self.client.post(reverse("report", args=[self.task.pk]), {"submission": uuid4()}).status_code, 302)
        request_url = reverse("request_leave", args=[child_pk])
        from .models import MailChallenge
        bind_household("member", guest.pk)
        set_local("chores.actor", guest.pk)
        MailChallenge.objects.filter(member=guest).update(sent_at=None)
        self.client.post(request_url, {"send": "1"})
        code = re.search(r"\b[0-9]{6}\b", mail.outbox[-1].body)[0]
        self.assertRedirects(self.client.post(request_url, {"code": code}), reverse("family_modes"))
        self.client.post(reverse("family_modes"), {"member": guest.pk})
        self.assertNotContains(self.client.get("/"), self.task.name)
        self.client.logout()
        from .models import MailChallenge
        bind_household("member", self.parent.pk)
        set_local("chores.actor", self.parent.pk)
        MailChallenge.objects.filter(member=self.parent).update(sent_at=None)
        self.login(self.parent)
        approve_url = reverse("approve_leave", args=[child_pk])
        MailChallenge.objects.filter(member=self.parent).update(sent_at=None)
        self.client.post(approve_url, {"send": "1"})
        code = re.search(r"\b[0-9]{6}\b", mail.outbox[-1].body)[0]
        self.assertRedirects(self.client.post(approve_url, {"code": code}), reverse("family_modes"))
        self.assertFalse(Member.objects.get(pk=child_pk).is_active)

    def test_child_creates_home_without_losing_existing_membership_or_passkey(self):
        from .models import Passkey
        from .test_mfa import mailed_code

        self.login(self.child)
        Passkey.objects.create(device_id=self.child.pk, credential_id="child-test-key", public_key=b"sample",
                               sign_count=4, user_handle=uuid4())
        signup = reverse("signup")
        self.assertContains(self.client.get(signup), self.child.email)
        self.client.post(signup, {"email": self.child.email.upper()})
        self.assertIn("親登録コード", mail.outbox[-1].subject)
        code = mailed_code()
        form = {"name": "新しい家庭の親", "family_name": "自分の家", "code": code}
        confirm = reverse("signup_code")
        self.assertEqual(self.client.post(confirm, {**form, "code": "999999" if code != "999999" else "000000"}).status_code, 200)
        self.assertRedirects(self.client.post(confirm, form), reverse("home"))
        parent = Member.objects.get(email=self.child.email)
        self.assertNotEqual(parent.household_id, self.home.pk)
        self.assertTrue(parent.is_parent)
        self.assertEqual(Passkey.objects.get(pk="child-test-key").device_id, parent.pk)
        modes = reverse("family_modes")
        self.assertRedirects(self.client.post(modes, {"member": self.child.pk}), reverse("home"))
        self.assertEqual(self.client.get(reverse("invite_child")).status_code, 403)
        self.assertEqual(Settlement.objects.get(pk=self.payment.pk).child_id, self.child.pk)
        self.assertContains(self.client.get("/"), self.task.name)
        self.assertNotContains(self.client.get("/"), self.foreign.name)
        self.assertContains(self.client.post(signup, {"email": self.child.email}), "すでに家庭を作成")
        self.assertRedirects(self.client.post(confirm, form), signup)

    def test_passkey_rows_are_scoped_to_the_active_identity(self):
        from .models import AccountAuthenticator, Passkey
        from .passkeys import consume, new_challenge
        bind_household("member", self.parent.pk)
        set_local("chores.actor", self.parent.pk)
        device = AccountAuthenticator.objects.create(member=self.parent)
        Passkey.objects.create(device=device, credential_id="test-credential", public_key=b"test",
                               sign_count=0, user_handle=uuid4())
        token = new_challenge(device)
        set_local("chores.actor", self.child.pk)
        self.assertFalse(Passkey.objects.exists())
        self.assertFalse(consume(device, token))
        set_local("chores.actor", self.parent.pk)
        self.assertTrue(consume(device, token))

    def test_profile_names_respect_web_role_and_family_scope(self):
        from .family import save_family_profile
        bind_household("member", self.parent.pk)
        set_local("chores.actor", self.parent.pk)
        save_family_profile(self.parent, "親の名前", "大きな家")
        self.assertEqual(Household.objects.get(pk=self.home.pk).name, "大きな家")
        set_local("chores.actor", self.child.pk)
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.save_family_profile(%s,%s)", ["子", "別の名前"])
            self.assertFalse(cursor.fetchone()[0])
        save_family_profile(self.child, "子どもの名前")
        self.child.refresh_from_db()
        self.assertEqual(self.child.label, "子どもの名前")
        self.assertEqual(Household.objects.get(pk=self.home.pk).name, "大きな家")
