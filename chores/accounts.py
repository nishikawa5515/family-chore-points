from datetime import timedelta
from hashlib import sha256
from secrets import randbelow
from smtplib import SMTPException
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.mail import send_mail
from django.db import connection, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .db_scope import bind_household, household_for, set_local
from .models import AccountAuthenticator, Household, Invitation, MailChallenge, Member, ParentSignup, Passkey, PasskeyChallenge
from .views import require_parent

INVITE_SALT = "chores.family-invitation"
LIFETIME = timedelta(days=3)
CHECK_LIFETIME = timedelta(minutes=30)
CHECK_SALT = "chores.mailbox-check"


class InviteForm(forms.Form):
    email = forms.EmailField(label="子どものメールアドレス", max_length=254)


class RegistrationForm(forms.Form):
    name = forms.CharField(label="表示名", max_length=80)


class AddressUnavailable(ValueError):
    pass


def registered_family(email):
    if connection.vendor == "postgresql":
        return household_for("email", email)
    return Member.objects.filter(email__iexact=email).values_list("household_id", flat=True).first()


def eligible_parent(email, family):
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.eligible_invited_parent(%s,%s)", [email, family])
            return cursor.fetchone()[0]
    parent = Member.objects.filter(email__iexact=email, is_active=True, role=Member.Role.PARENT).exclude(household_id=family).first()
    return parent is not None and not parent.child_modes.filter(household_id=family, is_active=True).exists()


def lock_registration(email):
    # One mailbox can have invitations from several families.
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [email.lower()])


@transaction.atomic
def issue_invitation(email, role, household):
    Household.objects.select_for_update().get(pk=household.pk)
    email = email.strip().lower()
    if role == Member.Role.PARENT:
        if Member.objects.filter(household=household, role=Member.Role.PARENT).exists():
            raise ValueError("親アカウントは登録済みです。")
        Invitation.objects.filter(household=household, role=Member.Role.PARENT).exclude(email=email).delete()
    now = timezone.now()
    if registered_family(email) is not None and not (
        role == Member.Role.CHILD and eligible_parent(email, household.pk)
    ):
        raise AddressUnavailable("このメールアドレスは登録済みです。")
    invite, created = Invitation.objects.select_for_update().get_or_create(
        email=email, household=household, defaults={"nonce": uuid4(), "role": role, "issued_at": now}
    )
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
    if isinstance(target, Invitation):
        kind, identity = "invite", str(target.nonce)
    else:
        kind, identity = "member", target.pk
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
                invite = Invitation.objects.select_for_update().get(email=form.cleaned_data["email"].lower(), household_id=request.user.household_id)
                send_check(request, invite)
        except AddressUnavailable:
            pass
        except (ValueError, OSError, SMTPException) as exc:
            form.add_error(None, mail_error(exc))
        if not form.errors:
            request.session["last_child_invite"] = {"parent": request.user.pk, "email": form.cleaned_data["email"]}
            return redirect("invite_next")
    return render(request, "chores/invite.html", {"form": form})


@login_required
@never_cache
@require_http_methods(["GET"])
def invite_next(request):
    require_parent(request.user)
    receipt = request.session.get("last_child_invite", {})
    if receipt.get("parent") != request.user.pk:
        return redirect("invite_child")
    return render(request, "chores/invite_next.html", {"email": receipt["email"]})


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
                messages.success(request, "メールアドレスを確認しました。")
                return redirect("home" if request.user.pk == target.pk else "login")
            return render(request, "chores/confirm_email.html", {"email": target.email})
        lock_registration(target.email)
        if registered_family(target.email) is not None:
            if target.role != Member.Role.CHILD or not eligible_parent(target.email, target.household_id):
                raise Http404("この招待は利用できません。")
            from .family import accept_child_mode
            return accept_child_mode(request, target)
        else:
            member = Member(role=target.role, household_id=target.household_id)
        member.email = member.verified_email = target.email.lower()
        member.username = "family-" + uuid4().hex
        form = RegistrationForm(request.POST if request.method == "POST" else None)
        if request.method == "POST" and form.is_valid():
            member.first_name = form.cleaned_data["name"]
            member.set_unusable_password()
            member.save()
            target.delete()
            request.session.pop("login_check", None)
            request.session["first_login"] = {"email": member.email, "method": "email",
                                              "until": (timezone.now() + timedelta(minutes=10)).timestamp()}
            messages.success(request, "登録しました。「次へ」を押して、メールでログインコードを受け取ってください。")
            return redirect("login")
        return render(request, "chores/join.html", {"form": form, "member": member})


def new_signup_household(ticket):
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.start_signup_household(%s)", [ticket.nonce])
            family_id = cursor.fetchone()[0]
    else:
        family_id = Household.objects.create(code=str(ticket.nonce)).pk
        Invitation.objects.create(email=ticket.email, household_id=family_id, role=Member.Role.PARENT,
                                  nonce=ticket.nonce, issued_at=timezone.now())
    set_local("chores.household", family_id)
    set_local("chores.confirmed_invite", ticket.nonce)
    return family_id


class SignupForm(forms.Form):
    email = forms.EmailField(label="親のメールアドレス", max_length=254)


class SignupCodeForm(RegistrationForm):
    family_name = forms.CharField(label="家庭名（あとから設定できます）", max_length=80, required=False)
    code = forms.RegexField(label="メールの6桁コード", regex=r"^[0-9]{6}$", max_length=6,
                           widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}))
    remember = forms.BooleanField(label="この端末でログインを記憶する（30日間）", required=False)


def signup_digest(nonce, code):
    return salted_hmac("chores.signup-code", str(nonce) + code, algorithm="sha256").hexdigest()


def create_linked_parent(child, member, ticket):
    # The original child profile owns all of its reports and settlements.
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.link_child_signup(%s,%s,%s,%s)",
                           [ticket.nonce, member.username, member.password, member.first_name])
            return Member.objects.get(pk=cursor.fetchone()[0])
    Member.objects.filter(pk=child.pk).update(email="", verified_email="", verification_sent_at=None)
    member.save()
    Member.objects.filter(pk=child.pk).update(login_owner=member)
    PasskeyChallenge.objects.filter(device_id=child.pk).delete()
    MailChallenge.objects.filter(member=child).delete()
    AccountAuthenticator.objects.filter(member=child).update(member_id=member.pk)
    Passkey.objects.filter(device_id=child.pk).update(device_id=member.pk)
    return member


@never_cache
@require_http_methods(["GET", "POST"])
@transaction.atomic
def signup(request):
    account = getattr(request, "account", None)
    child_email = account.email if account and not account.is_parent else ""
    form = SignupForm(request.POST if request.method == "POST" else None, initial={"email": child_email})
    if form.is_valid():
        email = form.cleaned_data["email"].lower()
        set_local("chores.signup_email", email)
        lock_registration(email)
        previous = request.session.get("parent_signup", {})
        browser_nonce = previous.get("nonce") if previous.get("email") == email else None
        own_email = account is not None and account.email.lower() == email
        if own_email and account.is_parent:
            form.add_error("email", "このアドレスではすでに家庭を作成しています。アカウント画面で親モードを選べます。")
            return render(request, "chores/signup.html", {"form": form})
        if (own_email or registered_family(email) is None) and settings.INVITE_EMAIL_ENABLED:
            ticket, _ = ParentSignup.objects.select_for_update().get_or_create(email=email)
            now = timezone.now()
            if (not ticket.blocked_until or ticket.blocked_until <= now) and (
                    not ticket.verification_sent_at or now - ticket.verification_sent_at >= timedelta(minutes=1)):
                code = f"{randbelow(1000000):06d}"
                nonce = uuid4()
                subject = ("【テスト】" if settings.IS_TEST_ENVIRONMENT else "") + "お手伝い通帳の親登録コード"
                try:
                    sent = send_mail(subject, f"親アカウントの登録コードは {code} です。5分以内に登録画面に入力してください。",
                                     settings.DEFAULT_FROM_EMAIL, [email])
                except (OSError, SMTPException):
                    sent = 0
                if sent:
                    ticket.nonce = nonce
                    ticket.code_digest = signup_digest(nonce, code)
                    ticket.verification_sent_at = now
                    ticket.save(update_fields=["nonce", "verification_sent_at", "code_digest"])
                    browser_nonce = str(nonce)
        if own_email and not browser_nonce:
            form.add_error(None, "確認コードを送れませんでした。少し時間をおいて、もう一度お試しください。")
            return render(request, "chores/signup.html", {"form": form})
        request.session["parent_signup"] = {"email": email, "nonce": browser_nonce,
                                            "child_id": account.pk if own_email else None}
        return redirect("signup_code")
    return render(request, "chores/signup.html", {"form": form})


@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def signup_code(request):
    from .mfa import complete_login
    pending = request.session.get("parent_signup")
    if not pending:
        return redirect("signup")
    form = SignupCodeForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        email = pending["email"]
        set_local("chores.signup_email", email)
        lock_registration(email)
        ticket = ParentSignup.objects.select_for_update().filter(email=email, nonce=pending["nonce"]).first()
        now = timezone.now()
        if (ticket and ticket.verification_sent_at and now - ticket.verification_sent_at < timedelta(minutes=5)
                and (not ticket.blocked_until or now >= ticket.blocked_until)):
            if constant_time_compare(ticket.code_digest, signup_digest(ticket.nonce, form.cleaned_data["code"])):
                child = None
                proofs = ["email"]
                if pending.get("child_id"):
                    account = getattr(request, "account", None)
                    if not account or account.pk != pending["child_id"]:
                        return redirect("signup")
                    child = Member.objects.select_for_update().filter(pk=account.pk, email__iexact=email, role="child",
                        is_active=True, login_owner__isnull=True, is_superuser=False, is_staff=False).first()
                    device = AccountAuthenticator.objects.select_for_update().filter(member=child).first()
                    from .mfa import two_steps_complete
                    proofs = sorted(set(request.session.get("login_proofs", [])) | {"email"})
                    if (not child or not device or str(device.version) != request.session.get("verified_device")
                            or (device.require_both and not two_steps_complete(proofs))):
                        return redirect("login")
                elif registered_family(email) is not None:
                    return redirect("login")
                member = Member(username="family-" + uuid4().hex, role=Member.Role.PARENT, email=email, verified_email=email,
                                first_name=form.cleaned_data["name"], household_id=new_signup_household(ticket))
                member.set_unusable_password()
                if child:
                    member = create_linked_parent(child, member, ticket)
                else:
                    member.save()
                Invitation.objects.get(nonce=ticket.nonce).delete()
                ticket.delete()
                set_local("chores.actor", member.pk)
                if form.cleaned_data["family_name"]:
                    from .family import save_family_profile
                    save_family_profile(member, member.first_name, form.cleaned_data["family_name"])
                device, _ = AccountAuthenticator.objects.get_or_create(member=member)
                return complete_login(request, {"proofs": proofs, "remember": form.cleaned_data["remember"],
                                                "next": reverse("home")}, member, device)
            ticket.failures += 1
            if ticket.failures >= 5:
                ticket.blocked_until = now + timedelta(minutes=5)
                ticket.failures = 0
                ticket.code_digest = ""
            ticket.save(update_fields=["failures", "blocked_until", "code_digest"])
        form.add_error("code", "コードを確認してください。登録済みの場合はログインしてください。")
    return render(request, "chores/signup_code.html", {"form": form, "email": pending["email"]})
