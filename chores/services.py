from datetime import timedelta

from django.db.models import Count, Max, Q

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .models import Award, Chore, Member, Report, Settlement
from .periods import following_month, period_of


class WorkflowError(Exception):
    """A rule prevented the requested action."""


def report_times(child, instant):
    midnight = timezone.localtime(instant).replace(hour=0, minute=0, second=0, microsecond=0)
    recent = Report.objects.filter(
        child=child, ending="", reported_at__gte=min(midnight, instant - timedelta(hours=4))
    ).values("chore_id").annotate(
        latest=Max("reported_at"), today=Count("pk", filter=Q(reported_at__gte=midnight))
    )
    times = {}
    for row in recent:
        available = row["latest"] + timedelta(hours=4)
        if row["today"] >= 3:
            available = max(available, midnight + timedelta(days=1))
        if available > instant:
            times[row["chore_id"]] = available
    return times


@transaction.atomic
def submit_report(child, chore_id, submission):
    if child.role != Member.Role.CHILD:
        raise PermissionDenied
    Member.objects.select_for_update().get(pk=child.pk)
    existing = Report.objects.filter(child=child, submission=submission).first()
    if existing:
        return existing
    chore = get_object_or_404(Chore.objects.select_for_update(), pk=chore_id, household_id=child.household_id, active=True)
    instant = timezone.now()
    available = report_times(child, instant).get(chore.pk)
    if available:
        next_time = timezone.localtime(available)
        raise WorkflowError(f"次の報告は {next_time:%m/%d %H:%M:%S} からです（4時間以上・1日3回まで）。")
    return Report.objects.create(
        child=child, chore=chore, submission=submission, name=chore.name,
        points=chore.points, reported_at=instant,
    )


def locked_report(report_id, actor):
    visible = Report.objects.filter(child__household_id=actor.household_id) if actor.is_parent else Report.objects.filter(child=actor)
    child_id = get_object_or_404(visible.only("child_id"), pk=report_id).child_id
    Member.objects.select_for_update().get(pk=child_id)
    return visible.select_related("award").get(pk=report_id)


@transaction.atomic
def approve(parent, report_id):
    if not parent.is_parent:
        raise PermissionDenied
    report = locked_report(report_id, parent)
    if report.ending:
        raise WorkflowError("終了した報告です。履歴を確認してください。")
    instant = timezone.now()
    award, _ = Award.objects.get_or_create(
        report=report, defaults={"parent": parent, "approved_at": instant, "month": period_of(instant)}
    )
    return award


@transaction.atomic
def end_report(actor, report_id, ending, reason=""):
    if actor.is_parent != (ending in {Report.End.RETURNED, Report.End.REVOKED}):
        raise PermissionDenied
    report = locked_report(report_id, actor)
    if report.ending == ending:
        return
    if report.ending:
        raise WorkflowError("この報告はすでに終了しています。")
    instant = timezone.now()
    award = getattr(report, "award", None)
    if ending == Report.End.REVOKED:
        if not award or award.month != period_of(instant):
            raise WorkflowError("承認の取り消しは、その精算期間の20日までです。")
    elif award:
        raise WorkflowError("承認待ちの報告が対象です。")
    if ending == Report.End.RETURNED and not 1 <= len(reason.strip()) <= 160:
        raise WorkflowError("差し戻し理由を1〜160文字で入力してください。")
    report.ending = ending
    report.ended_by = actor
    report.ended_at = instant
    report.reason = reason.strip() if ending == Report.End.RETURNED else ""
    report.save(update_fields=["ending", "ended_by", "ended_at", "reason"])


@transaction.atomic
def close_child_months(child_id):
    # Approval and closing serialize on the same child. Read the time after taking the lock.
    child = Member.objects.select_for_update().get(pk=child_id)
    current = period_of(timezone.now())
    month = period_of(child.date_joined)
    existing = set(child.settlements.values_list("month", flat=True))
    last_period = period_of(child.left_at) if child.left_at else None
    if last_period:
        # A parent may approve a pending report after the child's departure.
        latest_award = Award.objects.filter(report__child=child).aggregate(latest=Max("month"))["latest"]
        last_period = max(last_period, latest_award or last_period)
    while month < current and (last_period is None or month <= last_period):
        if month not in existing:
            amount = Award.objects.filter(report__child=child, report__ending="", month=month).aggregate(
                total=Sum("report__points", default=0)
            )["total"]
            Settlement.objects.create(child=child, month=month, amount=amount)
        month = following_month(month)


def close_months(*, household_id=None):
    children = Member.objects.filter(role=Member.Role.CHILD)
    if household_id is not None:
        children = children.filter(household_id=household_id)
    for child_id in children.values_list("pk", flat=True):
        close_child_months(child_id)
