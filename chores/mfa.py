from datetime import timedelta
from uuid import uuid4

import pyotp
import segno
from cryptography.fernet import Fernet
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.backends import BaseBackend
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from . import passkeys
from .db_scope import bind_household, set_local
from .mailcodes import send_challenge, verify_challenge
from .models import AccountAuthenticator, Member


class MailboxBackend(BaseBackend):
    # Login is performed only by complete_login after proof of a registered factor.
    def get_user(self, user_id):
        return Member.objects.filter(pk=user_id, is_active=True, login_owner__isnull=True).first()


class LoginForm(forms.Form):
    username = forms.EmailField(label="メールアドレス", max_length=254,
                                widget=forms.EmailInput(attrs={"autocomplete": "username"}))
    method = forms.ChoiceField(label="ログイン方法", widget=forms.RadioSelect, choices=[
        ("email", "メールでコードを受け取る"), ("passkey", "パスキーでログイン"), ("app", "認証アプリのコードでログイン"),
    ])
    remember = forms.BooleanField(label="この端末でログインを記憶する（30日間）", required=False)


class CodeForm(forms.Form):
    code = forms.RegexField(label="6桁のコード", regex=r"^[0-9]{6}$", max_length=6,
                           widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}))


def now_plus(minutes):
    return (timezone.now() + timedelta(minutes=minutes)).timestamp()


@never_cache
@require_http_methods(["GET", "POST"])
@transaction.atomic
def start_login(request):
    previous = request.session.get("login_check", {})
    if previous.get("until", 0) <= timezone.now().timestamp():
        previous = {}
    draft = previous or request.session.get("first_login", {})
    initial = {}
    if draft.get("until", 0) > timezone.now().timestamp():
        initial = {"username": draft["email"], "remember": draft.get("remember", False),
                   "method": draft.get("method")}
    form = LoginForm(request.POST if request.method == "POST" else None, initial=initial)
    destination = request.POST.get("next") or request.GET.get("next") or previous.get("next") or reverse("home")
    if not url_has_allowed_host_and_scheme(destination, {request.get_host()}, require_https=request.is_secure()):
        destination = reverse("home")
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["username"].lower()
        bind_household("email", email)
        member = Member.objects.filter(email__iexact=email, login_owner__isnull=True, is_active=True).first()
        method = form.cleaned_data["method"]
        request.session.flush()
        pending = {"email": email, "method": method, "remember": form.cleaned_data["remember"], "next": destination,
                   "until": now_plus(10), "id": None, "proofs": []}
        if member:
            set_local("chores.actor", member.pk)
            device, _ = AccountAuthenticator.objects.get_or_create(member=member)
            pending.update(id=member.pk, version=str(device.version))
            if (previous.get("id") == member.pk and previous.get("email") == email
                    and previous.get("version") == str(device.version)):
                pending["nonce"] = previous.get("nonce")
            if method == "email":
                pending["nonce"] = send_challenge(member, "login") or pending.get("nonce")
        if method == "passkey":
            pending["challenge"] = passkeys.new_challenge(device if member else None)
        request.session["login_check"] = pending
        request.session.set_expiry(600)
        return redirect("second_factor")
    return render(request, "chores/login.html", {"form": form, "next": destination})


def check_totp(device, secret, code):
    now = timezone.now()
    if device.blocked_until and device.blocked_until > now:
        return False
    try:
        step = pyotp.TOTP(secret).verify_and_get_timecode(code, for_time=now, valid_window=1)
    except pyotp.OTPVerificationError:
        step = -1
    if step > device.last_step:
        device.last_step, device.failures = step, 0
        device.save(update_fields=["last_step", "failures"])
        return True
    device.failures += 1
    if device.failures >= 5:
        device.blocked_until = now + timedelta(minutes=5)
        device.failures = 0
    device.save(update_fields=["failures", "blocked_until"])
    return False


def complete_login(request, pending, member, device):
    request.session.flush()
    login(request, member, backend="chores.mfa.MailboxBackend")
    request.session["verified_device"] = str(device.version)
    request.session["login_proofs"] = pending["proofs"]
    request.session["recent_login"] = now_plus(10)
    request.session.set_expiry(timezone.now() + timedelta(days=30) if pending["remember"] else 0)
    if not device.secret and not device.offered:
        device.offered = True
        device.save(update_fields=["offered"])
        request.session["security_next"] = pending["next"]
        return redirect("security")
    return redirect(pending["next"])


@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def second_factor(request):
    pending = request.session.get("login_check")
    if not pending or pending["until"] <= timezone.now().timestamp():
        request.session.pop("login_check", None)
        return redirect("login")
    member = device = None
    if pending["id"]:
        bind_household("member", pending["id"])
        set_local("chores.actor", pending["id"])
        member = Member.objects.select_for_update().filter(pk=pending["id"], email__iexact=pending["email"],
                                                           login_owner__isnull=True, is_active=True).first()
        if member:
            device = AccountAuthenticator.objects.select_for_update().filter(member=member, version=pending["version"]).first()
    method = pending["method"]
    if request.method == "POST" and request.POST.get("resend") and method == "email":
        nonce = send_challenge(member, "login") if device else None
        if nonce:
            pending["nonce"] = nonce
            request.session["login_check"] = pending
        messages.info(request, "送信できる場合はメールが届きます。再送は1分に1回です。")
        return redirect("second_factor")
    if request.method == "POST" and request.POST.get("fallback") and pending["proofs"] == ["app"] and method == "passkey":
        pending["method"] = "email"
        pending["nonce"] = send_challenge(member, "login") if device else None
        request.session["login_check"] = pending
        return redirect("second_factor")
    form = CodeForm(request.POST if request.method == "POST" else None)
    if method == "passkey":
        token = pending.get("challenge")
        if request.method == "GET" and token:
            return render(request, "chores/passkey.html", {"options": passkeys.assertion_options(request, token),
                                                          "allow_fallback": pending["proofs"] == ["app"]})
        valid = device and passkeys.check_assertion(request, device, token)
        if not valid:
            messages.error(request, "パスキーを確認できませんでした。ログイン方法を選び直してください。")
            return redirect("login")
    else:
        valid = False
        if form.is_valid() and device:
            if method == "email":
                valid = verify_challenge(member, "login", pending.get("nonce"), form.cleaned_data["code"])
            elif method == "app" and device.secret:
                secret = Fernet(settings.MFA_ENCRYPTION_KEY).decrypt(bytes(device.secret)).decode()
                valid = check_totp(device, secret, form.cleaned_data["code"])
    if valid:
        pending["proofs"].append(method)
        if method == "email" and member.needs_email_check:
            member.verified_email = member.email.lower()
            member.save(update_fields=["verified_email"])
        if device.require_both and not two_steps_complete(pending["proofs"]):
            if method != "app":
                pending["method"] = "app"
            elif device.passkeys.exists():
                pending["method"] = "passkey"
                pending["challenge"] = passkeys.new_challenge(device)
            else:
                pending["method"] = "email"
                pending["nonce"] = send_challenge(member, "login")
            request.session["login_check"] = pending
            return redirect("second_factor")
        return complete_login(request, pending, member, device)
    if form.is_valid():
        form.add_error("code", "コードを確認してください。期限切れ・使用済みのコードは使えません。")
    return render(request, "chores/mfa.html", {"form": form, "method": method, "email": pending["email"]})


def two_steps_complete(proofs):
    return "app" in proofs and ("passkey" in proofs or "email" in proofs)


class AccountSecurityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        if not request.user.is_authenticated:
            return
        device = AccountAuthenticator.objects.filter(member=request.user).first()
        version = request.session.get("verified_device")
        if (device or version) and (not device or str(device.version) != version or
                (device.require_both and not two_steps_complete(request.session.get("login_proofs", [])))):
            logout(request)
            return redirect("login")


@login_required
@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def security(request):
    return security_controls(request)


def security_controls(request, account_context=None):
    # Configuring the authenticating account is allowed only in its own primary mode.
    account = request.account
    if request.user.pk != account.pk:
        raise PermissionDenied
    account_page = reverse("family_modes")
    if request.method == "GET" and request.GET.get("from") == "account":
        request.session.pop("security_next", None)
    destination_page = "family_modes" if account_context is not None else "security"
    action = request.POST.get("action")
    key = "authenticator_setup"
    email_key = "email_setup"
    if action == "later":
        for item in (key, email_key, "passkey_registration"):
            request.session.pop(item, None)
        destination = request.session.pop("security_next", account_page)
        return redirect(account_page if destination == reverse("security") else destination)
    device = AccountAuthenticator.objects.select_for_update().get(member=account)
    recent = request.session.get("recent_login", 0) > timezone.now().timestamp()
    if not recent:
        request.session.pop(key, None)
        request.session.pop(email_key, None)
    if request.method == "POST" and not recent:
        return redirect(reverse("login") + "?next=" + reverse(destination_page))
    email_registered = bool(account.email and not account.needs_email_check)
    email_form = CodeForm(request.POST if action == "email_confirm" else None)
    if action == "email_start" and not email_registered:
        nonce = send_challenge(account, "email_registration")
        if nonce:
            request.session[email_key] = nonce
            messages.success(request, "登録したアドレスに確認コードを送りました。")
        else:
            messages.error(request, "コードを送信できませんでした。1分以上待ってから再度お試しください。")
    if not email_registered and email_form.is_valid():
        if verify_challenge(account, "email_registration", request.session.get(email_key), email_form.cleaned_data["code"]):
            account.verified_email = account.email.lower()
            account.save(update_fields=["verified_email"])
            request.session.pop(email_key, None)
            messages.success(request, "メール認証を登録しました。")
            return redirect(destination_page)
        email_form.add_error("code", "コードまたは有効期限を確認してください。")
    form = CodeForm(request.POST if "code" in request.POST and not action else None)
    if request.method == "POST" and (action in ("setup", "policy") or form.is_bound):
        if action == "setup" and not device.secret:
            request.session[key] = Fernet(settings.MFA_ENCRYPTION_KEY).encrypt(pyotp.random_base32().encode()).decode()
        elif action == "policy" and device.secret:
            # Changing the two-step setting invalidates remembered sessions.
            if device.require_both and not two_steps_complete(request.session.get("login_proofs", [])):
                return redirect("login")
            device.require_both = request.POST.get("both") == "on"
            device.version = uuid4()
            device.save(update_fields=["require_both", "version"])
            logout(request)
            messages.info(request, "設定を保存しました。選んだ方法でログインしてください。")
            return redirect("login")
    context = {"device": device, "form": form, "email_registered": email_registered, "email_form": email_form,
               "email_pending": bool(request.session.get(email_key)), "has_passkey": device.passkeys.exists()}
    if not device.secret and request.session.get(key):
        encrypted = request.session[key].encode()
        secret = Fernet(settings.MFA_ENCRYPTION_KEY).decrypt(encrypted).decode()
        if form.is_valid():
            if check_totp(device, secret, form.cleaned_data["code"]):
                device.secret = encrypted
                device.require_both = request.POST.get("both") == "on"
                device.version = uuid4()
                device.save(update_fields=["secret", "require_both", "version"])
                request.session["verified_device"] = str(device.version)
                request.session["login_proofs"] = sorted(set(request.session.get("login_proofs", [])) | {"app"})
                request.session.pop(key, None)
                messages.success(request, "認証アプリを登録しました。")
                return redirect(destination_page)
            form.add_error("code", "コードを確認してください。")
        issuer = "お手伝い通帳 テスト" if settings.IS_TEST_ENVIRONMENT else "お手伝い通帳"
        uri = pyotp.TOTP(secret).provisioning_uri(account.email, issuer_name=issuer)
        context.update(secret=secret, qr=mark_safe(segno.make_qr(uri).svg_inline(scale=3)))
    context["can_register"] = True
    if account_context is not None:
        return render(request, "chores/family_modes.html", {**account_context, **context, "on_account": True})
    return render(request, "chores/security.html", context)
