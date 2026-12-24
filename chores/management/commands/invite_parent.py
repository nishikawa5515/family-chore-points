from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.core.exceptions import ValidationError

from chores.accounts import issue_invitation
from chores.models import Member


class Command(BaseCommand):
    help = "最初の親アカウント用の一度だけ使える登録パスを発行します。"

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, email, **options):
        if Member.objects.filter(role=Member.Role.PARENT).exists():
            raise CommandError("親アカウントは登録済みです。")
        try:
            validate_email(email)
            self.stdout.write(issue_invitation(email, Member.Role.PARENT))
        except (ValueError, ValidationError) as exc:
            raise CommandError(str(exc)) from exc
