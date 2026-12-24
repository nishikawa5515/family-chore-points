from datetime import timedelta
from uuid import uuid4

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import AccountAuthenticator, Household, Member, Passkey, PasskeyChallenge
from .passkeys import consume, new_challenge
from .test_mfa import email_login, mailed_code


@override_settings(INVITE_EMAIL_ENABLED=True)
class PasskeyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        family = Household.objects.create(code="passkeys")
        cls.parent = Member.objects.create_user("owner", email="parent@example.test", household=family, role="parent")
        cls.child = Member.objects.create_user("child", email="child@example.test", household=family)
        cls.other = Member.objects.create_user("guest", email="other@example.test", role="parent",
                                               household=Household.objects.create(code="other-key-family"))

    def test_challenges_are_scoped_single_use_and_expire(self):
        d1 = AccountAuthenticator.objects.create(member=self.parent)
        d2 = AccountAuthenticator.objects.create(member=self.child)
        token = new_challenge(d1)
        self.assertFalse(consume(d2, token))
        self.assertTrue(consume(d1, token))
        self.assertFalse(consume(d1, token))
        token = new_challenge(d1)
        PasskeyChallenge.objects.filter(pk=token).update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertFalse(consume(d1, token))

    def test_registration_requires_recent_identity_and_valid_response(self):
        url = reverse("register_passkey")
        email_login(self, self.child)
        page = self.client.post(url)
        options = page.context["options"]
        self.assertEqual(options["authenticatorSelection"]["userVerification"], "required")
        self.assertEqual(options["rp"]["id"], "testserver")
        self.client.post(url, {"credential": "{}"})
        self.assertFalse(Passkey.objects.exists())
        session = self.client.session
        session["recent_login"] = 0
        session.save()
        self.assertRedirects(self.client.post(url), reverse("login")+"?next="+reverse("security"))
        self.client.logout()
        self.client.post(reverse("login"), {"username": self.parent.email, "method": "passkey"})
        self.assertRedirects(self.client.post(reverse("second_factor"), {"credential": "{}"}), reverse("login"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_account_methods_belong_to_identity_in_both_modes(self):
        email_login(self, self.other)
        profile = Member.objects.create_user("linked", household=self.parent.household, login_owner=self.other)
        Passkey.objects.create(device_id=self.other.pk, credential_id="sample-id", public_key=b"dummy", sign_count=0,
                               user_handle=uuid4())
        url = reverse("family_modes")
        self.assertTrue(self.client.get(url).context["has_passkey"])
        self.client.post(url, {"member": profile.pk})
        page = self.client.get(url)
        self.assertTrue(page.context["has_passkey"])
        self.assertFalse(page.context["has_app"])
        self.assertContains(page, "新しい家庭を作成する")
        self.assertEqual(self.client.post(reverse("register_passkey")).status_code, 403)
        self.client.logout()
        email_login(self, self.parent)
        self.assertFalse(self.client.get(url).context["has_passkey"])

    def test_signed_in_child_can_create_separate_home_after_email_check(self):
        email_login(self, self.child)
        self.client.post(reverse("signup"), {"email": "new-home@example.test"})
        self.assertEqual(self.client.session["_auth_user_id"], str(self.child.pk))
        self.client.post(reverse("signup_code"), {"name": "新しい親", "code": mailed_code()})
        new_parent = Member.objects.get(email="new-home@example.test")
        self.assertTrue(new_parent.is_parent)
        self.assertNotEqual(new_parent.household_id, self.child.household_id)
        self.child.refresh_from_db()
        self.assertFalse(self.child.is_parent)
        self.assertEqual(self.client.session["_auth_user_id"], str(new_parent.pk))

    @override_settings(SHOW_PRODUCTION_LABEL=False)
    def test_release_label_switch_keeps_test_label(self):
        with override_settings(IS_TEST_ENVIRONMENT=False):
            page = self.client.get(reverse("login"))
            self.assertNotContains(page, "【ベータ版】")
            self.assertNotContains(page, 'class="environment-label"')
        with override_settings(IS_TEST_ENVIRONMENT=True):
            self.assertContains(self.client.get(reverse("login")), "【テスト】")

    def test_settings_back_cancels_setup_and_returns_to_account(self):
        from cryptography.fernet import Fernet
        url = reverse("security")
        email_login(self, self.child)
        page = self.client.get(url + "?from=account")
        self.assertContains(page, "登録済み", count=1)
        self.assertContains(page, "未登録", count=2)
        self.assertContains(page, 'aria-label="パスキー認証を登録"')
        with override_settings(MFA_ENCRYPTION_KEY=Fernet.generate_key()):
            setup = self.client.post(url, {"action": "setup"})
            self.assertContains(setup, "←")
            self.assertContains(setup, "このスマホで手入力する")
            self.assertRedirects(self.client.post(url, {"action": "later"}), reverse("family_modes"))
            self.assertNotContains(self.client.get(url), "このスマホで手入力する")

    def test_methods_can_be_registered_directly_on_account(self):
        from cryptography.fernet import Fernet
        import pyotp
        email_login(self, self.child)
        url = reverse("family_modes")
        page = self.client.get(url)
        self.assertContains(page, "登録する", count=2)
        self.assertNotContains(page, "ログイン方法の設定")
        with override_settings(MFA_ENCRYPTION_KEY=Fernet.generate_key()):
            setup = self.client.post(url, {"action": "setup"})
            self.assertContains(setup, "家庭の作成")
            code = pyotp.TOTP(setup.context["secret"]).now()
            self.assertRedirects(self.client.post(url, {"code": code}), url)
        self.assertContains(self.client.get(url), "登録する", count=1)

    def test_email_registration_stays_on_settings(self):
        from .models import MailChallenge
        url = reverse("security")
        email_login(self, self.child)
        Member.objects.filter(pk=self.child.pk).update(verified_email="")
        MailChallenge.objects.filter(member=self.child).update(sent_at=None)
        self.assertContains(self.client.get(url), 'aria-label="メール認証を登録"')
        self.assertContains(self.client.post(url, {"action": "email_start"}), "コードを確認")
        self.assertRedirects(self.client.post(url, {"action": "email_confirm", "code": mailed_code()}), url)
        self.assertNotContains(self.client.get(url), 'aria-label="メール認証を登録"')
