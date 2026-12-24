from datetime import date
from io import StringIO
from uuid import uuid4

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Award, Chore, Household, Invitation, Member, Settlement
from .services import approve, submit_report


class HouseholdTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.a = Household.objects.create(code="a")
        cls.b = Household.objects.create(code="b")
        cls.parent = Member.objects.create_user("parent-a", household=cls.a, role="parent")
        cls.child = Member.objects.create_user("child-a", household=cls.a)
        cls.other_parent = Member.objects.create_user("parent-b", household=cls.b, role="parent")
        cls.other_child = Member.objects.create_user("child-b", household=cls.b, first_name="別家庭の子")
        cls.task = Chore.objects.create(household=cls.b, name="別家庭のお手伝い", points=10)
        cls.record = submit_report(cls.other_child, cls.task.pk, uuid4())
        cls.payment = Settlement.objects.create(child=cls.other_child, month=date(2024, 1, 1), amount=10)

    def test_family_lists_actions_and_balances(self):
        for member in [self.parent, self.child]:
            self.client.force_login(member)
            for route in ["home", "history", "settlements"]:
                response = self.client.get(reverse(route))
                self.assertNotContains(response, self.other_child.label)
                self.assertNotContains(response, self.task.name)
        response = self.client.post(reverse("report", args=[self.task.pk]), {"submission": uuid4()})
        self.assertEqual(response.status_code, 404)
        self.client.force_login(self.parent)
        self.assertNotContains(self.client.get(reverse("catalog")), self.task.name)
        for route, obj in [("edit_chore", self.task), ("approve", self.record), ("return_report", self.record),
                           ("revoke", self.record), ("mark_paid", self.payment)]:
            with self.subTest(route=route):
                self.assertEqual(self.client.post(reverse(route, args=[obj.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("mark_paid", args=[self.payment.pk])).status_code, 404)
        self.assertFalse(Award.objects.exists())
        self.payment.refresh_from_db()
        self.assertIsNone(self.payment.paid_at)
        approve(self.other_parent, self.record.pk)
        self.assertEqual(self.client.get(reverse("home")).context["balance"], 0)
        self.client.force_login(self.other_parent)
        self.assertEqual(self.client.get(reverse("home")).context["balance"], 10)

    @override_settings(INVITE_EMAIL_ENABLED=True)
    def test_invites_cannot_replace_another_households_pending_parent(self):
        stream = StringIO()
        call_command("invite_parent", "new@example.org", household="c", stdout=stream)
        url = stream.getvalue().strip()
        self.client.force_login(self.parent)
        self.client.post(reverse("invite_child"), {"email": "new@example.org"})
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.client.post(url).status_code, 200)
        self.assertEqual(len(mail.outbox), 2)
        invite = Invitation.objects.get(email="new@example.org", role="parent")
        self.assertEqual((invite.household.code, invite.role), ("c", Member.Role.PARENT))
        self.client.force_login(self.child)
        self.assertEqual(self.client.post(reverse("invite_child"), {"email": "other@example.org"}).status_code, 403)

    def test_generated_child_invite_retains_scope(self):
        self.client.force_login(self.parent)
        with self.settings(INVITE_EMAIL_ENABLED=True):
            self.client.post(reverse("invite_child"), {"email": "new-child@example.org",
                                                      "role": "parent", "household": self.b.pk})
        invite = Invitation.objects.get(email="new-child@example.org")
        self.assertEqual((invite.household, invite.role), (self.a, Member.Role.CHILD))
