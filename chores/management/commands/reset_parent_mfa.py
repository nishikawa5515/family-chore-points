from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from chores.models import Member, AccountAuthenticator


class Command(BaseCommand):
    help = "本人確認済みのアカウントの認証端末を解除し、次のログインで再登録できるようにします。"

    def add_arguments(self, parser):
        parser.add_argument("email")

    @transaction.atomic
    def handle(self, email, **options):
        member = Member.objects.select_for_update().filter(email__iexact=email, login_owner__isnull=True).first()
        if not member or not AccountAuthenticator.objects.filter(member=member).delete()[0]:
            raise CommandError("登録済みのアカウントの認証端末が見つかりません。")
        self.stdout.write("認証端末を解除しました。次回のログインでメール確認からやり直してください。")
