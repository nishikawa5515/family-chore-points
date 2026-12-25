from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.core.management import call_command
from django.db import close_old_connections, connection, connections
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from .models import Award, Chore, Household, Member, Report, Settlement
from .periods import payment_deadline, period_of
from .services import approve, close_child_months, submit_report

JST = ZoneInfo("Asia/Tokyo")


class FamilyWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.household = Household.objects.create(code="workflow")
        cls.start = datetime(2026, 3, 1, tzinfo=JST)
        cls.march_end = datetime(2026, 3, 20, 23, 59, 59, tzinfo=JST)
        cls.next_period = datetime(2026, 3, 21, tzinfo=JST)
        cls.parent = Member.objects.create_user(household=cls.household, username="parent", role="parent")
        cls.children = [
            Member.objects.create_user(household=cls.household, username=f"child-{n}", date_joined=cls.start) for n in range(3)
        ]
        cls.task = Chore.objects.create(household=cls.household, name="花に水をやる", points=20)

    def test_environment_label_on_login_and_family_screens(self):
        for is_test, label in [(True, "テスト"), (False, "ベータ版")]:
            with self.subTest(label=label), self.settings(IS_TEST_ENVIRONMENT=is_test):
                self.client.logout()
                pages = [self.client.get(reverse("login"))]
                for member in [self.parent, self.children[0]]:
                    self.client.force_login(member)
                    pages.append(self.client.get(reverse("home")))
                for page in pages:
                    self.assertContains(page, f'<span class="environment-label">{label}</span>', count=1)
                    self.assertContains(page, f"<title>【{label}】")
                    self.assertEqual(b"environment-header test-environment" in page.content, is_test)

    def report(self, child, submission=None):
        self.client.force_login(child)
        return self.client.post(reverse("report", args=[self.task.pk]), {
            "submission": submission or uuid4(), "points": 900, "child": self.children[-1].pk,
        })

    def test_report_retry_snapshot_approval_and_payout(self):
        child = self.children[0]
        key = uuid4()
        with patch("django.utils.timezone.now", return_value=self.march_end):
            self.assertEqual(self.report(child, key).status_code, 302)
            self.client.force_login(self.parent)
            self.client.post(reverse("edit_chore", args=[self.task.pk]), {"name": "水やり", "points": 30})
            self.report(child, key)
            record = Report.objects.get()
            self.assertEqual((record.child, record.points, record.name), (child, 20, "花に水をやる"))
            self.assertEqual(self.report(child).status_code, 404)
            self.client.force_login(self.parent)
            for _ in range(2):
                self.client.post(reverse("approve", args=[record.pk]), {"points": 999})
            self.assertEqual(Award.objects.get().month, self.start.date())
            self.assertEqual(self.client.get("/").context["balance"], 20)
            self.assertEqual(self.client.get(reverse("settlements")).context["records"].paginator.count, 0)
        with patch("django.utils.timezone.now", return_value=self.next_period):
            self.assertEqual(self.client.get("/").context["balance"], 0)
            self.client.get(reverse("settlements"))
            payout = Settlement.objects.get(child=child)
            self.assertEqual(payout.amount, 20)
            self.assertEqual(Settlement.objects.count(), 3)
            self.client.post(reverse("mark_paid", args=[payout.pk]), {"amount": 100})
            zero = Settlement.objects.get(child=self.children[1])
            self.client.post(reverse("mark_paid", args=[zero.pk]))
            zero.refresh_from_db()
            self.assertIsNone(zero.paid_at)
        next_close = datetime(2026, 4, 21, tzinfo=JST)
        with patch("django.utils.timezone.now", return_value=next_close):
            self.client.force_login(self.parent)
            self.client.post(reverse("mark_paid", args=[payout.pk]))
            call_command("close_months", verbosity=0)
            call_command("close_months", verbosity=0)
            self.assertEqual(Settlement.objects.count(), 6)
            payout.refresh_from_db()
            self.assertEqual((payout.amount, payout.paid_by, payout.paid_at), (20, self.parent, self.next_period))
            self.assertContains(self.client.get(reverse("history")), "花に水をやる")

    def test_history_filters_use_current_status_and_preserve_order_across_pages(self):
        child = self.children[0]
        self.client.force_login(child)
        url = reverse("history")
        for status in ("approved", "withdrawn", "returned", "revoked", "pending"):
            report = Report.objects.create(child=child, chore=self.task, name=status, reported_at=self.start,
                        points=10, submission=uuid4(), ending=status if status in Report.End.values else "")
            if status in ("approved", "revoked"):
                Award.objects.create(report=report, parent=self.parent, approved_at=self.start, month=self.start.date())
        for status in ("approved", "withdrawn", "returned", "revoked", "pending"):
            records = self.client.get(url, {"status": status}).context["records"]
            self.assertEqual([r.name for r in records], [status])
        for n in range(26):
            Report.objects.create(child=child, chore=self.task, name=str(n), points=10, submission=uuid4(),
                                  reported_at=self.start + timedelta(days=n+1))
        Report.objects.create(child=self.children[1], chore=self.task, name="sibling", points=10, submission=uuid4())
        options = {"status": "pending", "order": "oldest"}
        first = self.client.get(url, options)
        self.assertContains(first, "status=pending&amp;order=oldest&amp;page=2")
        self.assertEqual(first.context["records"][0].name, "pending")
        last = self.client.get(url, {**options, "page": 2}).context["records"]
        self.assertEqual([r.name for r in last], ["24", "25"])
        self.assertEqual(self.client.get(url).context["records"][0].name, "25")

    def test_history_fragment_uses_the_same_family_scope_and_actions_as_the_full_page(self):
        url = reverse("history")
        child, sibling, _ = self.children
        own_report = submit_report(child, self.task.pk, uuid4())
        submit_report(sibling, self.task.pk, uuid4())
        foreign_child = Member.objects.create_user("outside", household=Household.objects.create(code="outside"))
        foreign_task = Chore.objects.create(household=foreign_child.household, name="別の家庭のお手伝い", points=1)
        submit_report(foreign_child, foreign_task.pk, uuid4())
        fragment_headers = {"X-History-Fragment": "1"}
        self.assertRedirects(self.client.get(url, headers=fragment_headers), "/login/?next=/history/")
        for actor, expected in ((child, 1), (self.parent, 2)):
            self.client.force_login(actor)
            response = self.client.get(url, {"status": "pending", "order": "oldest"}, headers=fragment_headers)
            self.assertContains(response, f"報告 {expected} 件")
            self.assertContains(response, f'data-member="{actor.pk}" data-status="pending" data-order="oldest"')
            self.assertNotContains(response, foreign_task.name)
            self.assertNotContains(response, "<header")
            self.assertIn("X-History-Fragment", response.headers["Vary"])
            self.assertIn("no-store", response.headers["Cache-Control"])
            if actor == child:
                self.assertContains(response, reverse("withdraw", args=[own_report.pk]))
                self.assertContains(response, "csrfmiddlewaretoken")
            full = self.client.get(url)
            self.assertContains(full, "<header")
            self.assertContains(full, f"報告 {expected} 件")

    def test_pending_crosses_jst_month_boundary(self):
        with patch("django.utils.timezone.now", return_value=self.march_end):
            self.report(self.children[0])
        with patch("django.utils.timezone.now", return_value=self.next_period):
            self.client.force_login(self.parent)
            self.client.post(reverse("approve", args=[Report.objects.get().pk]))
            self.client.get(reverse("settlements"))
            self.assertEqual(Award.objects.get().month, date(2026, 4, 1))
            self.assertEqual(Settlement.objects.get(child=self.children[0]).amount, 0)
            self.assertEqual(self.client.get("/").context["balance"], 20)

    def test_child_permissions_and_history_isolation(self):
        child, other, _ = self.children
        request_id = uuid4()
        self.report(other, request_id)
        private_task = Chore.objects.create(household=self.household, name="書類をまとめる", points=50)
        private_report = submit_report(other, private_task.pk, uuid4())
        other_row = Settlement.objects.create(child=other, month=self.start.date(), amount=50)
        self.report(child, request_id)
        for name, args in [("approve", [private_report.pk]), ("new_chore", []),
                           ("edit_chore", [private_task.pk]), ("mark_paid", [other_row.pk])]:
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 403)
        self.assertNotContains(self.client.get(reverse("history")), private_task.name)
        rows = self.client.get(reverse("settlements")).context["records"]
        self.assertTrue(all(row.child == child for row in rows))
        self.assertFalse(Award.objects.exists())
        self.assertEqual(self.client.get(reverse("catalog")).status_code, 403)
        self.assertEqual(self.client.get(reverse("report", args=[private_task.pk])).status_code, 405)

    def test_private_pages_and_csrf(self):
        for name in ("home", "catalog", "history", "settlements"):
            self.assertRedirects(self.client.get(reverse(name)), f"/login/?next={reverse(name)}")
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.parent)
        self.assertEqual(client.post(reverse("new_chore"), {"name": "掃除", "points": 1}).status_code, 403)
        self.assertEqual(self.client.get("/login/").status_code, 200)

    def test_parent_creates_tasks_and_child_reports_again(self):
        self.client.force_login(self.parent)
        url = reverse("new_chore")
        self.assertEqual(self.client.post(url, {"name": "掃除", "points": 0}).status_code, 200)
        self.assertEqual(self.client.post(url, {"name": "掃除", "points": 3, "active": "on"}).status_code, 302)
        self.assertTrue(Chore.objects.filter(name="掃除", active=True, points=3).exists())
        self.assertEqual(self.client.post(reverse("report", args=[self.task.pk])).status_code, 403)
        self.report(self.children[0])
        self.report(self.children[0])
        self.assertEqual(Report.objects.count(), 1)
        self.assertEqual(self.client.get("/").context["balance"], 0)
        self.assertEqual(self.client.get("/").context["pending_count"], 1)


    def test_spacing_midnight_and_three_per_jst_day(self):
        child, other, _ = self.children
        start = datetime(2026, 4, 2, 23, tzinfo=JST)
        # 23:00 JST on day one. Day two's accepted submissions are at 03:00, 07:00, 11:00.
        attempts = [
            (timedelta(), 1), (timedelta(hours=1), 1),
            (timedelta(hours=4, seconds=-1), 1), (timedelta(hours=4), 2),
            (timedelta(hours=8), 3), (timedelta(hours=12), 4), (timedelta(hours=16), 4),
            (timedelta(hours=25, seconds=-1), 4), (timedelta(hours=25), 5),
        ]
        for elapsed, expected_count in attempts:
            with self.subTest(elapsed=elapsed), patch.object(timezone, "now", return_value=start + elapsed):
                self.report(child)
                self.assertEqual(Report.objects.filter(child=child).count(), expected_count)
        with patch.object(timezone, "now", return_value=start + timedelta(hours=16)):
            self.report(other)
            self.assertEqual(Report.objects.filter(child=other).count(), 1)

    def test_withdrawn_and_returned_reports_do_not_use_a_daily_slot(self):
        morning = datetime(2026, 4, 3, 7, tzinfo=JST)
        for child, action, ending in [
            (self.children[0], "withdraw", Report.End.WITHDRAWN),
            (self.children[1], "return_report", Report.End.RETURNED),
        ]:
            with self.subTest(action=action):
                records = Report.objects.filter(child=child, chore=self.task)
                for hour in (0, 4, 8):
                    with patch.object(timezone, "now", return_value=morning + timedelta(hours=hour)):
                        self.report(child)
                        if hour == 0:
                            self.client.force_login(self.parent)
                            self.client.post(reverse("approve", args=[records.get().pk]))
                self.assertEqual(records.count(), 3)
                with patch.object(timezone, "now", return_value=morning + timedelta(hours=12)):
                    self.report(child)
                    self.assertEqual(records.count(), 3)
                    self.assertNotContains(self.client.get("/"), "完了を報告")
                    latest = records.latest("pk")
                    self.client.force_login(child if action == "withdraw" else self.parent)
                    self.client.post(reverse(action, args=[latest.pk]), {"reason": "もう一度確認してね"})
                    latest.refresh_from_db()
                    self.assertEqual(latest.ending, ending)
                    self.client.force_login(child)
                    self.assertContains(self.client.get("/"), "完了を報告")
                    self.report(child)
                    self.assertEqual(records.count(), 4)
                    self.assertEqual(records.filter(ending="").count(), 3)
                with patch.object(timezone, "now", return_value=morning + timedelta(hours=16)):
                    self.report(child)
                    self.assertEqual(records.count(), 4)

    def test_return_withdraw_and_revoke_restore_reporting(self):
        child, sibling, _ = self.children
        with patch.object(timezone, "now", return_value=self.march_end):
            self.report(child)
            first = Report.objects.get()
            self.client.force_login(sibling)
            self.assertEqual(self.client.post(reverse("withdraw", args=[first.pk])).status_code, 404)
            self.assertEqual(self.client.post(reverse("return_report", args=[first.pk])).status_code, 403)
            self.client.force_login(child)
            self.client.post(reverse("withdraw", args=[first.pk]))
            self.report(child)
            second = Report.objects.latest("pk")
            self.client.force_login(self.parent)
            self.client.post(reverse("return_report", args=[second.pk]), {"reason": " "})
            second.refresh_from_db()
            self.assertFalse(second.ending)
            self.client.post(reverse("return_report", args=[second.pk]), {"reason": "台所も確認してね"})
            self.report(child)
            third = Report.objects.latest("pk")
            self.assertContains(self.client.get(reverse("history")), "台所も確認してね")
            self.client.force_login(self.parent)
            for record in (first, second, third):
                self.client.post(reverse("approve", args=[record.pk]))
            self.assertEqual(Award.objects.count(), 1)
            self.client.force_login(sibling)
            self.assertContains(self.client.get("/"), child.label)
            self.assertContains(self.client.get("/"), "20 pt")
            self.assertNotContains(self.client.get(reverse("history")), "台所も確認してね")
            self.client.force_login(self.parent)
            self.client.post(reverse("revoke", args=[third.pk]))
            self.assertEqual(self.client.get("/").context["balance"], 0)
            self.client.post(reverse("approve", args=[third.pk]))
            self.report(child)
            fourth = Report.objects.latest("pk")
            self.assertEqual(Report.objects.filter(ending="").count(), 1)
            self.client.force_login(self.parent)
            self.client.post(reverse("approve", args=[fourth.pk]))
        with patch.object(timezone, "now", return_value=self.next_period):
            self.client.post(reverse("revoke", args=[fourth.pk]))
            fourth.refresh_from_db()
            self.assertFalse(fourth.ending)
            self.client.get(reverse("settlements"))
            self.assertEqual(Settlement.objects.get(child=child).amount, 20)

    def test_payment_gate_and_calendar(self):
        self.assertEqual(period_of(datetime(2026, 12, 21, tzinfo=JST)), date(2027, 1, 1))
        self.assertEqual(payment_deadline(date(2028, 2, 1)), date(2028, 2, 29))
        row = Settlement.objects.create(child=self.children[0], month=self.start.date(), amount=20)
        with patch.object(timezone, "now", return_value=self.march_end):
            self.client.force_login(self.parent)
            self.assertNotContains(self.client.get(reverse("settlements")), reverse("mark_paid", args=[row.pk]))
            self.client.post(reverse("mark_paid", args=[row.pk]))
            row.refresh_from_db()
            self.assertIsNone(row.paid_at)
        with patch.object(timezone, "now", return_value=self.next_period):
            self.assertContains(self.client.get(reverse("settlements")), reverse("mark_paid", args=[row.pk]))
            self.client.post(reverse("mark_paid", args=[row.pk]))
            row.refresh_from_db()
            self.assertEqual(row.paid_at, self.next_period)


@skipUnless(connection.vendor == "postgresql", "行ロックの検証にはPostgreSQLを使用します。")
class ConcurrencyTests(TransactionTestCase):
    def test_simultaneous_reports_approvals_and_closings(self):
        household = Household.objects.create(code="concurrency")
        parent = Member.objects.create_user(household=household, username="parent", role="parent")
        child = Member.objects.create_user(household=household, username="child")
        child.date_joined = datetime(2026, 3, 1, tzinfo=JST)
        child.save()
        chore = Chore.objects.create(household=household, name="食器を洗う", points=30)
        key = uuid4()

        def race(*jobs):
            start = Barrier(len(jobs))

            def run(job):
                close_old_connections()
                try:
                    start.wait(timeout=10)
                    job()
                finally:
                    connections.close_all()

            with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
                list(pool.map(run, jobs))

        def report():
            submit_report(child, chore.pk, key)

        race(report, report)
        record = Report.objects.get()
        with patch.object(timezone, "now", return_value=datetime(2026, 4, 1, tzinfo=JST)):
            race(lambda: approve(parent, record.pk), lambda: approve(parent, record.pk),
                 lambda: close_child_months(child.pk), lambda: close_child_months(child.pk))
        self.assertEqual(Award.objects.get().month.month, 4)
        self.assertEqual(Settlement.objects.get().amount, 0)
        with patch.object(timezone, "now", return_value=datetime(2026, 5, 1, tzinfo=JST)):
            race(lambda: close_child_months(child.pk), lambda: close_child_months(child.pk))
        self.assertEqual(list(Settlement.objects.order_by("month").values_list("amount", flat=True)), [0, 30])
