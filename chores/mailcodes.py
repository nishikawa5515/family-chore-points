from datetime import timedelta
from secrets import randbelow, token_urlsafe
from smtplib import SMTPException

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import MailChallenge, Member


def digest(member, purpose, nonce, code):
    value = "|".join([str(member.pk), member.email.lower(), purpose, nonce, code])
    return salted_hmac("chores.mail-challenge", value, algorithm="sha256").hexdigest()


@transaction.atomic
def send_challenge(member, purpose):
    """Return the private browser binding only after SMTP has accepted the message."""
    if not settings.INVITE_EMAIL_ENABLED or not member.email:
        return None
    Member.objects.select_for_update().get(pk=member.pk)
    challenge, _ = MailChallenge.objects.select_for_update().get_or_create(member=member)
    now = timezone.now()
    if ((challenge.blocked_until and challenge.blocked_until > now)
            or (challenge.sent_at and now - challenge.sent_at < timedelta(minutes=1))):
        return None
    nonce = token_urlsafe(32)
    code = f"{randbelow(1000000):06d}"
    label = {"login": "ログイン", "email_registration": "メール認証の登録"}.get(purpose, "退会手続き")
    subject = ("【テスト】" if settings.IS_TEST_ENVIRONMENT else "") + f"お手伝い通帳の{label}コード"
    try:
        sent = send_mail(subject, f"{label}の確認コードは {code} です。5分以内に手続きを始めた画面に入力してください。",
                         settings.DEFAULT_FROM_EMAIL, [member.email])
    except (SMTPException, OSError):
        return None
    if sent != 1:
        return None
    challenge.digest = digest(member, purpose, nonce, code)
    challenge.sent_at = now
    challenge.save(update_fields=["digest", "sent_at"])
    return nonce


@transaction.atomic
def verify_challenge(member, purpose, nonce, code):
    if not nonce:
        return False
    challenge = MailChallenge.objects.select_for_update().filter(member=member).first()
    now = timezone.now()
    if (not challenge or not challenge.digest or not challenge.sent_at
            or now - challenge.sent_at >= timedelta(minutes=5)
            or (challenge.blocked_until and challenge.blocked_until > now)):
        return False
    valid = constant_time_compare(challenge.digest, digest(member, purpose, nonce, code))
    if valid:
        challenge.digest = ""
        challenge.failures = 0
    else:
        challenge.failures += 1
        if challenge.failures >= 5:
            challenge.digest = ""
            challenge.blocked_until = now + timedelta(minutes=5)
            challenge.failures = 0
    challenge.save(update_fields=["digest", "failures", "blocked_until"])
    return valid
