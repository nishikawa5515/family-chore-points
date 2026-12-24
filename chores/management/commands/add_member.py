from getpass import getpass
from uuid import uuid4

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError

from chores.models import Household, Member


class Command(BaseCommand):
    help = "家族用のアカウントを作成します。"

    def add_arguments(self, parser):
        parser.add_argument("role", choices=Member.Role.values)
        parser.add_argument("email")
        parser.add_argument("--name", default="")
        parser.add_argument("--household", default="home")

    def handle(self, role, email, name, household, **options):
        try:
            family = Household.objects.get(code=household)
        except Household.DoesNotExist as exc:
            raise CommandError("家庭コードを確認してください。") from exc
        member = Member(household=family, role=role, username="family-" + uuid4().hex, email=email.strip().lower(), first_name=name)
        if not member.email:
            raise CommandError("メールアドレスを入力してください。")
        password = getpass("パスワード: ")
        if password != getpass("もう一度: "):
            raise CommandError("入力したパスワードが一致しません。")
        member.set_password(password)
        try:
            member.full_clean()
            validate_password(password, member)
            member.save(force_insert=True)
        except (ValidationError, IntegrityError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(f"{member.label} のアカウントを作成しました。")
