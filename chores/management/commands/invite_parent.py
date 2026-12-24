from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.core.exceptions import ValidationError

from chores.accounts import issue_invitation
from django.db import transaction

from chores.models import Household, Member


class Command(BaseCommand):
    help = "最初の親アカウント用の一度だけ使える登録パスを発行します。"

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("--household", default="home", help="家庭ごとに異なる英数字のコード")

    @transaction.atomic
    def handle(self, email, household, **options):
        try:
            validate_email(email)
            field = Household._meta.get_field("code")
            field.clean(household, None)
            family, _ = Household.objects.get_or_create(code=household)
            self.stdout.write(issue_invitation(email, Member.Role.PARENT, family))
        except (ValueError, ValidationError) as exc:
            raise CommandError(str(exc)) from exc
