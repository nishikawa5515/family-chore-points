from django.core.management.base import BaseCommand

from chores.services import close_months


class Command(BaseCommand):
    help = "終了した月のお手伝いポイントを子どもごとに精算します。"

    def handle(self, *args, **options):
        close_months()
        self.stdout.write("終了した月の精算が完了しました。")
