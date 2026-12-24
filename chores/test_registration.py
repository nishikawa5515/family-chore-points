from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .accounts import issue_invitation
from .models import Member


class RegistrationTests(TestCase):
    def test_first_parent_and_child_invitation(self):
        parent_url = issue_invitation("Parent@example.org", Member.Role.PARENT)
        password = "A-strong-demo-password-493"
        data = {"name": "保護者", "new_password1": password, "new_password2": password}
        self.assertRedirects(self.client.post(parent_url, data), reverse("login"))
        self.assertEqual(self.client.get(parent_url).status_code, 404)
        self.client.post(reverse("login"), {"username": "PARENT@example.org", "password": password})
        self.assertContains(self.client.get("/"), "子どもを招待")
        with override_settings(INVITE_EMAIL_ENABLED=True):
            response = self.client.post(reverse("invite_child"), {"email": "Child@example.org"})
        child_url = response.context["link"]
        self.assertIn(child_url, mail.outbox[0].body)
        self.client.logout()
        self.client.post(child_url, {**data, "name": "そら", "role": "parent"})
        child = Member.objects.get(email="child@example.org")
        self.assertEqual(child.role, Member.Role.CHILD)
        self.client.post(reverse("login"), {"username": "child@example.org", "password": password})
        self.assertEqual(self.client.get(reverse("invite_child")).status_code, 403)

    def test_expiry_reissue_and_existing_addresses(self):
        email = "child@example.org"
        earlier = issue_invitation(email, Member.Role.CHILD)
        later = issue_invitation(email.upper(), Member.Role.CHILD)
        self.assertEqual(self.client.get(earlier).status_code, 404)
        self.assertEqual(self.client.get(later).status_code, 200)
        with patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(days=4)):
            self.assertEqual(self.client.get(later).status_code, 404)
        Member.objects.create_user("old", email=email)
        with self.assertRaises(ValueError):
            issue_invitation(email, Member.Role.CHILD)
