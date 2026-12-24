from datetime import timedelta
from smtplib import SMTPException
from uuid import uuid4

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, SetPasswordForm
from django.core import signing
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .models import Invitation, Member
from .views import require_parent

INVITE_SALT = "chores.family-invitation"
LIFETIME = timedelta(days=3)


class FamilyLoginForm(AuthenticationForm):
    username = forms.CharField(label="メールアドレスまたはユーザー名", max_length=254,
                               widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True}))

    def clean_username(self):
        value = self.cleaned_data["username"].strip()
        if "@" in value:
            account = Member.objects.filter(email__iexact=value).values_list("username", flat=True).first()
            if account:
                return account
        return value


class InviteForm(forms.Form):
    email = forms.EmailField(label="子どものメールアドレス", max_length=254)


class RegistrationForm(SetPasswordForm):
    name = forms.CharField(label="表示名", max_length=80)
    field_order = ["name", "new_password1", "new_password2"]


@transaction.atomic
def issue_invitation(email, role):
    email = email.strip().lower()
    if Member.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).exists():
        raise ValueError("このメールアドレスは登録済みです。")
    if role == Member.Role.PARENT:
        if Member.objects.filter(role=Member.Role.PARENT).exists():
            raise ValueError("親アカウントは登録済みです。")
        Invitation.objects.filter(role=Member.Role.PARENT).exclude(email=email).delete()
    invite, _ = Invitation.objects.update_or_create(
        email=email, defaults={"nonce": uuid4(), "role": role, "issued_at": timezone.now()}
    )
    token = signing.dumps(str(invite.nonce), salt=INVITE_SALT)
    return reverse("join", args=[token])


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def invite_child(request):
    require_parent(request.user)
    form = InviteForm(request.POST if request.method == "POST" else None)
    link = ""
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        try:
            link = request.build_absolute_uri(issue_invitation(email, Member.Role.CHILD))
        except ValueError as exc:
            form.add_error("email", str(exc))
        else:
            if settings.INVITE_EMAIL_ENABLED:
                try:
                    send_mail("お手伝い帳への招待", f"3日以内に開き、パスワードを設定してください。\n{link}",
                              settings.DEFAULT_FROM_EMAIL, [email])
                except (OSError, SMTPException):
                    messages.error(request, "メールを送信できませんでした。招待リンクを本人に渡してください。")
                else:
                    messages.success(request, "招待メールを送信しました。")
    return render(request, "chores/invite.html", {"form": form, "link": link})


@never_cache
@require_http_methods(["GET", "POST"])
def join(request, token):
    try:
        nonce = signing.loads(token, salt=INVITE_SALT, max_age=LIFETIME)
    except signing.BadSignature:
        raise Http404("招待が無効か期限切れです。")
    with transaction.atomic():
        invite = Invitation.objects.select_for_update().filter(
            nonce=nonce, issued_at__gt=timezone.now() - LIFETIME,
        ).first()
        if not invite:
            raise Http404("招待が無効か使用済みです。")
        member = Member(email=invite.email, username="family-" + uuid4().hex, role=invite.role)
        form = RegistrationForm(member, request.POST if request.method == "POST" else None)
        if request.method == "POST" and form.is_valid():
            member.first_name = form.cleaned_data["name"]
            form.save()
            invite.delete()
            messages.success(request, "登録しました。メールアドレスとパスワードでログインしてください。")
            return redirect("login")
    response = render(request, "chores/join.html", {"form": form, "invite": invite})
    response["Referrer-Policy"] = "no-referrer"
    return response
