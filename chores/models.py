from uuid import uuid4

from django.contrib.auth.models import AbstractUser
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from .periods import payment_deadline


class Household(models.Model):
    code = models.SlugField(unique=True)


class Member(AbstractUser):
    class Role(models.TextChoices):
        PARENT = "parent", "親"
        CHILD = "child", "子ども"

    household = models.ForeignKey(Household, on_delete=models.PROTECT)
    role = models.CharField(max_length=6, choices=Role, default=Role.CHILD)

    verified_email = models.EmailField(blank=True, default="")
    verification_sent_at = models.DateTimeField(null=True)

    REQUIRED_FIELDS = ["email", "household"]

    class Meta(AbstractUser.Meta):
        constraints = [
            models.UniqueConstraint(fields=["household"], condition=models.Q(role="parent"),
                                    name="one_parent_per_household"),
            models.UniqueConstraint(models.functions.Lower("email"), condition=~models.Q(email=""),
                                    name="unique_member_email_case_insensitive"),
        ]

    @property
    def needs_email_check(self):
        return bool(self.email and self.verified_email != self.email.lower())

    @property
    def label(self):
        return self.first_name or self.username

    @property
    def is_parent(self):
        return self.role == self.Role.PARENT


class Chore(models.Model):
    household = models.ForeignKey(Household, on_delete=models.PROTECT)
    name = models.CharField("お手伝いの名前", max_length=80)
    points = models.PositiveIntegerField("ポイント", validators=[MinValueValidator(1)])
    active = models.BooleanField("報告を受け付ける", default=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(points__gt=0), name="positive_chore_points")]


class Report(models.Model):
    class End(models.TextChoices):
        WITHDRAWN = "withdrawn", "本人取り消し"
        RETURNED = "returned", "差し戻し"
        REVOKED = "revoked", "承認取り消し"

    ending = models.CharField(max_length=10, choices=End, blank=True, default="")
    ended_at = models.DateTimeField(null=True)
    ended_by = models.ForeignKey(Member, null=True, related_name="ended_reports", on_delete=models.PROTECT)
    reason = models.CharField(max_length=160, blank=True, default="")
    child = models.ForeignKey(Member, on_delete=models.PROTECT)
    chore = models.ForeignKey(Chore, on_delete=models.PROTECT)
    name = models.CharField(max_length=80)
    points = models.PositiveIntegerField()
    submission = models.UUIDField()
    reported_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["child", "submission"], name="unique_child_submission")]


class Award(models.Model):
    report = models.OneToOneField(Report, on_delete=models.PROTECT)
    parent = models.ForeignKey(Member, on_delete=models.PROTECT)
    approved_at = models.DateTimeField()
    month = models.DateField(db_index=True)
    # The approved amount is the immutable point snapshot on the report.


class Settlement(models.Model):
    child = models.ForeignKey(Member, related_name="settlements", on_delete=models.PROTECT)
    month = models.DateField()
    amount = models.PositiveBigIntegerField()
    closed_at = models.DateTimeField(default=timezone.now)
    @property
    def deadline(self):
        return payment_deadline(self.month)

    paid_at = models.DateTimeField(null=True)
    paid_by = models.ForeignKey(Member, null=True, related_name="payments", on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["child", "month"], name="unique_child_month")]


class Invitation(models.Model):
    email = models.EmailField(unique=True)
    household = models.ForeignKey(Household, on_delete=models.PROTECT)
    role = models.CharField(max_length=6, choices=Member.Role)
    nonce = models.UUIDField(unique=True)
    issued_at = models.DateTimeField()
    verification_sent_at = models.DateTimeField(null=True)


class ParentAuthenticator(models.Model):
    member = models.OneToOneField(Member, primary_key=True, on_delete=models.CASCADE)
    secret = models.BinaryField(default=bytes)
    version = models.UUIDField(default=uuid4)
    last_step = models.BigIntegerField(default=-1)
    failures = models.PositiveSmallIntegerField(default=0)
    blocked_until = models.DateTimeField(null=True)
