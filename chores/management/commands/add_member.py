from getpass import getpass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError

from chores.models import Member


class Command(BaseCommand):
    help = "家族用のアカウントを作成します。"

    def add_arguments(self, parser):
        parser.add_argument("role", choices=Member.Role.values)
        parser.add_argument("username")
        parser.add_argument("--name", default="")

    def handle(self, role, username, name, **options):
        member = Member(role=role, username=username, first_name=name)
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
