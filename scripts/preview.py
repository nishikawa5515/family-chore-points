"""Start a loopback-only Django review session with disposable family records."""
import argparse
import os
import secrets
import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import django
from django.conf import settings
from django.core.management import call_command
from django.utils import timezone


def seed_family():
    from chores.models import Award, Chore, Household, Member, Report, Settlement
    from chores.periods import period_of
    from chores.services import close_child_months

    household = Household.objects.create(code="preview")
    def demo_member(username, name, family, **fields):
        email = f"{username}@example.test"
        return Member.objects.create_user(username, email=email, verified_email=email, household=family,
                                          first_name=name, **fields)

    parent = demo_member("parent", "親", household, role="parent")
    current = period_of(timezone.now())
    previous = (current - timedelta(days=1)).replace(day=1)
    earned = datetime.combine(previous.replace(day=15), time(10), tzinfo=timezone.get_current_timezone())
    child = demo_member("child", "そら", household, date_joined=earned)
    demo_member("sibling", "はる", household)
    other = Household.objects.create(code="preview-two")
    demo_member("parent2", "別の家庭の親", other, role="parent")
    demo_member("child2", "りく", other)
    Chore.objects.create(household=other, name="鉢植えの水やり", points=30)
    cleaning = Chore.objects.create(household=household, name="お風呂そうじ", points=100)
    Chore.objects.create(household=household, name="食器をならべる", points=20)
    for n in range(3):
        when = earned + timedelta(days=n)
        report = Report.objects.create(child=child, chore=cleaning, name=cleaning.name,
                                       points=cleaning.points, submission=uuid4(), reported_at=when)
        Award.objects.create(report=report, parent=parent, approved_at=when, month=previous)
    close_child_months(child.pk)
    return Settlement.objects.get(child=child, month=previous)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(DJANGO_SETTINGS_MODULE="config.settings", DJANGO_DEV="1")
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18743)
    port = parser.parse_args().port
    with TemporaryDirectory(prefix="family-points-review-") as folder:
        settings.DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3",
                                         "NAME": Path(folder) / "review.sqlite3"}}
        settings.SECRET_KEY = secrets.token_urlsafe(48)
        settings.ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
        settings.STATIC_ROOT = Path(folder) / "static"
        settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
        settings.INVITE_EMAIL_ENABLED = True
        settings.ROOT_URLCONF = "scripts.review_urls"
        settings.SESSION_COOKIE_NAME = f"review_session_{port}"
        settings.CSRF_COOKIE_NAME = f"review_csrf_{port}"
        from cryptography.fernet import Fernet
        settings.MFA_ENCRYPTION_KEY = Fernet.generate_key()
        django.setup()
        call_command("migrate", verbosity=0)
        call_command("collectstatic", interactive=False, verbosity=0)
        payout = seed_family()
        print(f"支払い画面 http://127.0.0.1:{port}/settlements/{payout.pk}/paid/", flush=True)
        print(f"親 parent@example.test ／ 子ども child@example.test ／ コードは「テストで送ったメール」で確認", flush=True)
        print("別の家庭：親 parent2@example.test ／ 子ども child2@example.test", flush=True)
        call_command("runserver", f"127.0.0.1:{port}", use_reloader=False)
