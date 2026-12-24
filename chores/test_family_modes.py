import re
from urllib.parse import urlsplit

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Household, Invitation, Member


def mailed_path():
    return urlsplit(re.search(r"https?://\S+", mail.outbox[-1].body)[0]).path


@override_settings(INVITE_EMAIL_ENABLED=True)
class FamilyModeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.parents = []
        for name in ("host", "guest", "unrelated"):
            email = name + "@example.test"
            cls.parents.append(Member.objects.create_user(name, email=email, verified_email=email, role="parent",
                                                          household=Household.objects.create(code=name), first_name=name))

    def test_signup_verifies_mailbox_and_isolates_new_household(self):
        original_count = Household.objects.count()
        self.client.post(reverse("signup"), {"email": "new@example.test"})
        from .test_mfa import mailed_code
        path = reverse("signup_code")
        code = mailed_code()
        self.assertEqual(Household.objects.count(), original_count)
        self.assertNotContains(self.client.get(path), 'type="password"')
        self.client.post(path, {"name": "new", "family_name": "新しい家", "code": code, "household": self.parents[0].household_id, "role": "child"})
        parent = Member.objects.get(email="new@example.test")
        self.assertTrue(parent.is_parent)
        self.assertEqual(parent.household.name, "新しい家")
        self.assertFalse(parent.has_usable_password())
        self.assertNotIn(parent.household_id, [p.household_id for p in self.parents])
        self.assertRedirects(self.client.post(path, {"name": "again", "code": code}), reverse("signup"))

    def test_child_signup_code_is_bound_to_the_logged_in_owner(self):
        from django.test import Client
        from .test_mfa import email_login, mailed_code
        address = "child@example.test"
        child = Member.objects.create_user("child", email=address, household=self.parents[0].household)
        email_login(self, child)
        self.client.post(reverse("signup"), {"email": address})
        code = mailed_code()
        count = len(mail.outbox)
        other = Client()
        for account in (None, self.parents[1]):
            if account:
                other.force_login(account)
            other.post(reverse("signup"), {"email": address})
            other.post(reverse("signup_code"), {"name": "other", "code": code})
            self.assertEqual(len(mail.outbox), count)
        self.assertFalse(Member.objects.get(pk=child.pk).is_parent)
        self.client.post(reverse("signup_code"), {"name": "new parent", "code": code})
        child.refresh_from_db()
        self.assertEqual(child.login_owner.email, address)
        self.assertEqual(child.household_id, self.parents[0].household_id)
        self.assertNotEqual(child.login_owner.household_id, child.household_id)

    def test_invitation_needs_correct_account_and_is_consumed(self):
        host, guest, unrelated = self.parents
        self.client.force_login(host)
        self.client.post(reverse("invite_child"), {"email": host.email})
        self.assertFalse(Invitation.objects.exists())
        self.client.post(reverse("invite_child"), {"email": guest.email})
        path = mailed_path()
        self.client.logout()
        self.assertEqual(self.client.post(path).status_code, 302)
        self.client.force_login(unrelated)
        self.assertEqual(self.client.post(path).status_code, 403)
        self.client.force_login(guest)
        self.assertContains(self.client.get(path), "子どもとして参加")
        self.client.post(path)
        child = Member.objects.get(login_owner=guest)
        self.assertEqual(child.household_id, host.household_id)
        self.assertFalse(child.has_usable_password())
        self.assertContains(self.client.get("/"), "お手伝いを報告")
        self.assertEqual(self.client.get(reverse("invite_child")).status_code, 403)
        self.assertEqual(self.client.post(reverse("family_modes"), {"member": host.pk}).status_code, 403)
        self.client.post(reverse("family_modes"), {"member": guest.pk})
        self.assertContains(self.client.get("/"), "子どもを招待")
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_departure_needs_both_people_and_preserves_history(self):
        from datetime import date
        from .models import Settlement

        host, guest, unrelated = self.parents
        child = Member.objects.create_user("linked", household=host.household, role="child", login_owner=guest)
        settlement = Settlement.objects.create(child=child, month=date(2024, 1, 1), amount=125)
        request_url = reverse("request_leave", args=[child.pk])
        approve_url = reverse("approve_leave", args=[child.pk])
        self.client.force_login(guest)
        self.client.post(reverse("family_modes"), {"member": child.pk})
        self.client.post(request_url, {"code": "000000"})
        child.refresh_from_db()
        self.assertIsNone(child.leave_requested_at)
        self.client.post(request_url, {"send": "1"})
        self.assertEqual(mail.outbox[-1].to, [guest.email])
        code = re.search(r"\b[0-9]{6}\b", mail.outbox[-1].body)[0]
        self.client.post(request_url, {"code": code})
        child.refresh_from_db()
        self.assertTrue(child.is_active)
        self.assertIsNotNone(child.leave_requested_at)
        self.assertEqual(self.client.post(approve_url, {"code": code}).status_code, 403)
        self.client.logout()
        self.client.force_login(unrelated)
        self.assertEqual(self.client.post(approve_url, {"send": "1"}).status_code, 404)
        self.client.force_login(host)
        self.client.post(approve_url, {"send": "1"})
        self.assertEqual(mail.outbox[-1].to, [host.email])
        parent_code = re.search(r"\b[0-9]{6}\b", mail.outbox[-1].body)[0]
        self.client.post(approve_url, {"code": parent_code})
        child.refresh_from_db()
        guest.refresh_from_db()
        self.assertFalse(child.is_active)
        self.assertEqual(child.leave_approved_by, host)
        self.assertTrue(guest.is_active)
        self.assertTrue(Settlement.objects.filter(pk=settlement.pk, amount=125).exists())
        self.client.force_login(guest)
        self.assertEqual(self.client.post(reverse("family_modes"), {"member": child.pk}).status_code, 403)

    def test_names_are_saved_only_for_the_selected_membership(self):
        host, guest, _ = self.parents
        linked = Member.objects.create_user("linked-person", first_name="元の名前", role="child",
                                             household=host.household, login_owner=guest)
        url = reverse("family_modes")
        self.client.force_login(host)
        self.client.post(url, {"action": "profile", "profile": host.pk, "display_name": "お母さん", "family_name": "山の家"})
        self.assertContains(self.client.get("/"), "山の家")
        self.client.force_login(guest)
        self.client.post(url, {"action": "profile", "profile": guest.pk, "display_name": "お父さん", "family_name": "海の家"})
        self.assertContains(self.client.get(url), "山の家")
        self.client.post(url, {"member": linked.pk})
        forbidden = {"action": "profile", "profile": linked.pk, "display_name": "子ども", "family_name": "変更"}
        self.assertEqual(self.client.post(url, forbidden).status_code, 403)
        self.assertEqual(self.client.post(url, {**forbidden, "profile": guest.pk}).status_code, 403)
        self.client.post(url, {"action": "profile", "profile": linked.pk, "display_name": "たろう"})
        self.assertContains(self.client.get(url), "たろう")
        self.client.post(url, {"member": guest.pk})
        guest.refresh_from_db()
        self.assertEqual(guest.label, "お父さん")
        self.assertEqual(guest.household.name, "海の家")
        linked.refresh_from_db()
        self.assertEqual(linked.label, "たろう")
        self.assertEqual(linked.household.name, "山の家")
