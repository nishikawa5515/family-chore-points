from datetime import timedelta
from hashlib import sha256
from smtplib import SMTPException
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.core import signing
from django.core.mail import send_mail
from django.db import IntegrityError, connection, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .db_scope import bind_household, household_for, set_local
from .models import Household, Invitation, Member
from .views import require_parent

INVITE_SALT = "chores.family-invitation"
LIFETIME = timedelta(days=3)
CHECK_LIFETIME = timedelta(minutes=30)
CHECK_SALT = "chores.mailbox-check"


class FamilyLoginForm(forms.Form):
    username = forms.EmailField(label="メールアドレス", max_length=254,
                                widget=forms.EmailInput(attrs={"autocomplete": "username", "autofocus": True}))
    password = forms.CharField(label="パスワード", strip=False,
                               widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

    remember = forms.BooleanField(label="この端末でログインを記憶する（30日間）", required=False)

    def __init__(self, request=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        self.user = None

    @transaction.atomic
    def clean(self):
        data = super().clean()
        if "username" not in data or "password" not in data:
            return data
        bind_household("email", data["username"])
        try:
            member = Member.objects.get(email__iexact=data["username"])
        except Member.DoesNotExist:
            # Match Django's password hashing cost for an unknown account.
            Member().set_password(data["password"])
        else:
            self.user = authenticate(self.request, username=member.username, password=data["password"])
        if self.user is None:
            raise forms.ValidationError("メールアドレスまたはパスワードを確認してください。", code="invalid_login")
        return data

    def get_user(self):
        return self.user


class InviteForm(forms.Form):
    email = forms.EmailField(label="子どものメールアドレス", max_length=254)


class RegistrationForm(SetPasswordForm):
    name = forms.CharField(label="表示名", max_length=80)
    field_order = ["name", "new_password1", "new_password2"]


class AddressUnavailable(ValueError):
    pass


@transaction.atomic
def issue_invitation(email, role, household):
    Household.objects.select_for_update().get(pk=household.pk)
    email = email.strip().lower()
    if role == Member.Role.PARENT:
        if Member.objects.filter(household=household, role=Member.Role.PARENT).exists():
            raise ValueError("親アカウントは登録済みです。")
        Invitation.objects.filter(household=household, role=Member.Role.PARENT).exclude(email=email).delete()
    now = timezone.now()
    try:
        with transaction.atomic():
            invite, created = Invitation.objects.select_for_update().get_or_create(
                email=email, defaults={"nonce": uuid4(), "role": role, "household": household, "issued_at": now}
            )
    except IntegrityError as exc:
        # An invite owned by another household is invisible to the web role.
        if getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None) == "chores_invitation_email_key":
            raise AddressUnavailable("このメールアドレスには別の招待があります。") from exc
        raise
    registered = (household_for("email", email) is not None if connection.vendor == "postgresql"
                  else Member.objects.filter(email__iexact=email).exists())
    if registered:
        raise AddressUnavailable("このメールアドレスは登録済みです。")
    if not created:
        if invite.household_id != household.pk or invite.role != role:
            raise AddressUnavailable("このメールアドレスには別の招待が発行されています。")
        invite.nonce = uuid4()
        invite.issued_at = now
        invite.save(update_fields=["nonce", "issued_at"])
    token = signing.dumps(str(invite.nonce), salt=INVITE_SALT)
    return reverse("join", args=[token])


def send_check(request, target):
    """Caller holds the target row lock until the mail handoff is recorded."""
    now = timezone.now()
    if not settings.INVITE_EMAIL_ENABLED:
        raise ValueError("メール送信の設定を準備中です。時間をおいてお試しください。")
    if target.verification_sent_at and now - target.verification_sent_at < timedelta(minutes=1):
        raise ValueError("送信済みです。再送は1分後にできます。")
    target.verification_sent_at = now
    target.save(update_fields=["verification_sent_at"])
    kind, identity = ("invite", str(target.nonce)) if isinstance(target, Invitation) else ("member", target.pk)
    token = signing.dumps([kind, identity, now.isoformat(), email_fingerprint(target.email)], salt=CHECK_SALT)
    link = request.build_absolute_uri(reverse("confirm_email", args=[token]))
    sent = send_mail(
        ("【テスト】" if settings.IS_TEST_ENVIRONMENT else "") + "お手伝い通帳のメールアドレス確認",
        f"お手伝い通帳でこのメールアドレスを使うには、30分以内に次のリンクを開いてください。\n\n{link}"
        "\n\n心当たりがない場合は、このメールを破棄してください。",
        settings.DEFAULT_FROM_EMAIL, [target.email],
    )
    if sent != 1:
        raise SMTPException("SMTP handoff failed")


def email_fingerprint(email):
    return sha256(email.lower().encode("utf-8")).hexdigest()


def get_invite(token):
    try:
        nonce = signing.loads(token, salt=INVITE_SALT, max_age=LIFETIME)
    except signing.BadSignature:
        raise Http404("招待が無効か期限切れです。")
    bind_household("invite", nonce)
    invite = Invitation.objects.select_for_update().filter(
        nonce=nonce, issued_at__gt=timezone.now() - LIFETIME,
    ).first()
    if not invite:
        raise Http404("招待が無効か使用済みです。")
    return invite


def mail_error(error):
    return str(error) if isinstance(error, ValueError) else "メールを送信できませんでした。時間をおいて再度お試しください。"


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def invite_child(request):
    require_parent(request.user)
    form = InviteForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                issue_invitation(form.cleaned_data["email"], Member.Role.CHILD, request.user.household)
                invite = Invitation.objects.select_for_update().get(email=form.cleaned_data["email"].lower())
                send_check(request, invite)
        except AddressUnavailable:
            pass
        except (ValueError, OSError, SMTPException) as exc:
            form.add_error(None, mail_error(exc))
        if not form.errors:
            messages.success(request, "招待できる場合は、入力したアドレスに確認メールが届きます。")
            return redirect("invite_child")
    return render(request, "chores/invite.html", {"form": form})


@never_cache
@require_http_methods(["GET", "POST"])
def join(request, token):
    # Older, shareable invitation links can only request delivery to the invited mailbox.
    with transaction.atomic():
        invite = get_invite(token)
        if request.method == "POST":
            request_check(request, invite)
    return render(request, "chores/check_email.html", {"email": invite.email})


def request_check(request, target):
    try:
        with transaction.atomic():
            send_check(request, target)
    except (ValueError, OSError, SMTPException) as exc:
        messages.error(request, mail_error(exc))
    else:
        messages.success(request, "確認メールを送りました。受信箱を確認してください。")


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def check_account_email(request):
    with transaction.atomic():
        member = Member.objects.select_for_update().get(pk=request.user.pk)
        if not member.needs_email_check:
            return redirect("home")
        if request.method == "POST":
            request_check(request, member)
    return render(request, "chores/check_email.html", {"email": member.email})


@never_cache
@require_http_methods(["GET", "POST"])
def confirm_email(request, token):
    try:
        kind, identity, stamp, address = signing.loads(token, salt=CHECK_SALT, max_age=CHECK_LIFETIME)
    except signing.BadSignature:
        raise Http404("確認リンクの期限が切れたか、無効です。")
    with transaction.atomic():
        if kind == "invite":
            bind_household("invite", identity)
            set_local("chores.confirmed_invite", identity)
            invites = Invitation.objects.filter(nonce=identity, issued_at__gt=timezone.now() - LIFETIME)
            household_id = invites.values_list("household_id", flat=True).first()
            if household_id is None:
                raise Http404
            Household.objects.select_for_update().get(pk=household_id)
            target = invites.select_for_update().first()
        elif kind == "member":
            bind_household("member", identity)
            target = Member.objects.select_for_update().filter(pk=identity, is_active=True).first()
        else:
            raise Http404
        if (not target or not target.verification_sent_at
                or target.verification_sent_at.isoformat() != stamp
                or email_fingerprint(target.email) != address):
            raise Http404("確認リンクが無効か使用済みです。")
        if kind == "member":
            if request.method == "POST":
                target.verified_email = target.email.lower()
                target.verification_sent_at = None
                target.save(update_fields=["verified_email", "verification_sent_at"])
                if target.is_parent and settings.PARENT_MFA_REQUIRED:
                    from .mfa import record_mailbox_proof
                    record_mailbox_proof(request, target)
                    if request.session.get("mfa_pending", {}).get("id") == target.pk:
                        return redirect("second_factor")
                messages.success(request, "メールアドレスを確認しました。")
                return redirect("home" if request.user.pk == target.pk else "login")
            return render(request, "chores/confirm_email.html", {"email": target.email})
        member = Member(email=target.email, verified_email=target.email.lower(),
                        username="family-" + uuid4().hex, role=target.role, household_id=target.household_id)
        form = RegistrationForm(member, request.POST if request.method == "POST" else None)
        if request.method == "POST" and form.is_valid():
            member.first_name = form.cleaned_data["name"]
            form.save()
            target.delete()
            if member.is_parent and settings.PARENT_MFA_REQUIRED:
                from .mfa import record_mailbox_proof
                record_mailbox_proof(request, member)
            messages.success(request, "メールアドレスを確認して登録しました。ログインしてください。")
            return redirect("login")
        return render(request, "chores/join.html", {"form": form, "invite": target})
