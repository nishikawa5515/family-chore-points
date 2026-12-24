from django.core.management.base import BaseCommand

from django.utils import timezone

from chores.accounts import LIFETIME
from chores.models import Invitation
from chores.services import close_months


class Command(BaseCommand):
    help = "終了した月のお手伝いポイントを子どもごとに精算します。"

    def handle(self, *args, **options):
        close_months()
        Invitation.objects.filter(issued_at__lte=timezone.now() - LIFETIME).delete()
        self.stdout.write("終了した月の精算が完了しました。")
