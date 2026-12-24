from datetime import timedelta

import pyotp
import segno
from cryptography.fernet import Fernet
from django import forms
from django.conf import settings
from django.contrib.auth import login, logout
from django.contrib.auth.views import LoginView
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .accounts import request_check
from .db_scope import bind_household, set_local
from .models import Member, ParentAuthenticator


def expires_in(minutes):
    return (timezone.now() + timedelta(minutes=minutes)).timestamp()


def record_mailbox_proof(request, member):
    request.session["mfa_mailbox"] = [member.pk, member.email.lower(), expires_in(15)]


def has_mailbox_proof(request, member):
    proof = request.session.get("mfa_mailbox")
    return bool(proof and proof[:2] == [member.pk, member.email.lower()] and proof[2] > timezone.now().timestamp())


def remember_session(request, remember):
    request.session.set_expiry(timezone.now() + timedelta(days=30) if remember else 0)


class FamilyLoginView(LoginView):
    def form_valid(self, form):
        request = self.request
        member = form.get_user()
        remember = form.cleaned_data["remember"]
        if member.is_parent:
            set_local("chores.actor", member.pk)
            device = ParentAuthenticator.objects.filter(member=member).first()
            if settings.PARENT_MFA_REQUIRED or (device and device.secret):
                proof = request.session.get("mfa_mailbox")
                destination = self.get_success_url()
                request.session.flush()
                if proof:
                    request.session["mfa_mailbox"] = proof
                request.session["mfa_pending"] = {
                    "id": member.pk, "auth": member.get_session_auth_hash(), "until": expires_in(10),
                    "remember": remember, "next": destination, "backend": member.backend,
                    "version": str(device.version) if device else None,
                }
                request.session.set_expiry(600)
                return redirect("second_factor")
        response = super().form_valid(form)
        remember_session(self.request, remember)
        return response


class ParentMFAMiddleware:
    """Reject password-only parent sessions left over from before MFA activation."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        if not request.user.is_authenticated or not request.user.is_parent:
            return
        device = ParentAuthenticator.objects.filter(member=request.user).exclude(secret=b"").first()
        if (settings.PARENT_MFA_REQUIRED or device or request.session.get("mfa_verified")) and (
            not device or request.session.get("mfa_verified") != str(device.version)
        ):
            logout(request)
            return redirect("login")


class CodeForm(forms.Form):
    code = forms.RegexField(label="認証アプリの6桁コード", regex=r"^[0-9]{6}$", max_length=6,
                           widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}))


@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def second_factor(request):
    pending = request.session.get("mfa_pending")
    if not pending or pending["until"] <= timezone.now().timestamp():
        request.session.pop("mfa_pending", None)
        return redirect("login")
    bind_household("member", pending["id"])
    set_local("chores.actor", pending["id"])
    member = Member.objects.select_for_update().filter(pk=pending["id"], role=Member.Role.PARENT, is_active=True).first()
    if not member or not constant_time_compare(member.get_session_auth_hash(), pending["auth"]):
        request.session.flush()
        return redirect("login")
    device, _ = ParentAuthenticator.objects.select_for_update().get_or_create(member=member)
    if pending["version"] is not None and pending["version"] != str(device.version):
        request.session.flush()
        return redirect("login")
    if pending["version"] is None:
        pending["version"] = str(device.version)
        request.session["mfa_pending"] = pending
    enrolling = not device.secret
    if enrolling and not has_mailbox_proof(request, member):
        if request.method == "POST" and request.POST.get("send_mail") and member.email:
            request_check(request, member)
        return render(request, "chores/mfa_mail.html", {"email": member.email})
    cipher = Fernet(settings.MFA_ENCRYPTION_KEY)
    if enrolling:
        if "mfa_setup" not in request.session:
            request.session["mfa_setup"] = cipher.encrypt(pyotp.random_base32().encode()).decode()
        encrypted = request.session["mfa_setup"].encode()
    else:
        encrypted = bytes(device.secret)
    secret = cipher.decrypt(encrypted).decode()
    totp = pyotp.TOTP(secret)
    form = CodeForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        now = timezone.now()
        if device.blocked_until and now < device.blocked_until:
            form.add_error("code", "しばらく待ってから再度お試しください。")
        else:
            try:
                step = totp.verify_and_get_timecode(form.cleaned_data["code"], for_time=now, valid_window=1)
            except pyotp.OTPVerificationError:
                step = -1
            if step > device.last_step:
                device.secret = encrypted
                device.last_step = step
                device.failures = 0
                device.blocked_until = None
                device.save(update_fields=["secret", "last_step", "failures", "blocked_until"])
                request.session.flush()
                login(request, member, backend=pending["backend"])
                request.session["mfa_verified"] = str(device.version)
                remember_session(request, pending["remember"])
                return redirect(pending["next"])
            device.failures += 1
            if device.failures >= 5:
                device.blocked_until = now + timedelta(minutes=5)
                device.failures = 0
            device.save(update_fields=["failures", "blocked_until"])
            form.add_error("code", "コードを確認してください。使用済みの場合は次のコードを入力してください。")
    context = {"form": form, "enrolling": enrolling}
    if enrolling:
        issuer = "お手伝い通帳 テスト" if settings.IS_TEST_ENVIRONMENT else "お手伝い通帳"
        uri = totp.provisioning_uri(member.email, issuer_name=issuer)
        context.update(secret=secret, qr=mark_safe(segno.make_qr(uri).svg_inline(scale=3)))
    return render(request, "chores/mfa.html", context)
