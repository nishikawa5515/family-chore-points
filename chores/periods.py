from calendar import monthrange
from datetime import timedelta

from django.utils import timezone


def following_month(month):
    return (month.replace(day=1) + timedelta(days=32)).replace(day=1)


def period_of(instant):
    """Identify the period by the month containing its closing day (the 20th)."""
    day = timezone.localdate(instant)
    return day.replace(day=1) if day.day <= 20 else following_month(day)


def payment_deadline(period):
    return period.replace(day=monthrange(period.year, period.month)[1])
