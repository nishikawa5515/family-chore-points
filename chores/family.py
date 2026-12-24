from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .db_scope import set_local
from .mailcodes import send_challenge, verify_challenge
from .models import AccountAuthenticator, Member, Passkey
from .views import require_parent


def child_modes(account):
    if not account.is_parent:
        return []
    if connection.vendor == "postgresql":
        # The caller has already bound the authenticated account as actor.
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM public.child_modes_for_actor()")
            return cursor.fetchall()
    return [(child.pk, child.household_id, Member.objects.get(household_id=child.household_id, role="parent").label)
            for child in account.child_modes.filter(is_active=True).order_by("pk")]


class FamilyModeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        # Authenticate and check parent MFA in the identity's home family first.
        account = request.user
        if not account.is_authenticated:
            return
        request.account = account
        selected = request.session.get("child_mode")
        if selected is None or request.resolver_match.url_name in {
            "login", "second_factor", "logout", "join", "confirm_email", "check_account_email", "signup",
        }:
            return
        for member_id, family_id, parent_name in child_modes(account):
            if member_id == selected:
                set_local("chores.household", family_id)
                members = Member.objects.filter(pk=selected, login_owner_id=account.pk, is_active=True, role="child")
                if request.method == "POST":
                    members = members.select_for_update()
                child = members.first()
                if child:
                    set_local("chores.actor", child.pk)
                    request.user = child
                    request.mode_family = parent_name
                    return
                break
        request.session.pop("child_mode", None)
        messages.info(request, "この子モードは終了しました。現在使える役割を確認してください。")
        return redirect("family_modes")


def accept_child_mode(request, invite):
    if not request.user.is_authenticated:
        return redirect_to_login(request.path)
    account = request.account
    if (not account.is_parent or account.household_id == invite.household_id
            or account.verified_email != invite.email or account.email.lower() != invite.email):
        raise PermissionDenied("招待を受け取った親アカウントでログインしてください。")
    parent = get_object_or_404(Member, household_id=invite.household_id, role="parent", is_active=True)
    if request.method == "POST":
        child = Member(login_owner_id=account.pk, household_id=invite.household_id, role="child",
                       username="family-" + uuid4().hex, first_name=account.label)
        child.set_unusable_password()
        child.save()
        invite.delete()
        request.session["child_mode"] = child.pk
        messages.success(request, f"{parent.label}さんの家庭に子どもとして参加しました。")
        return redirect("home")
    return render(request, "chores/accept_mode.html", {"parent": parent})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def modes(request):
    account = request.account
    set_local("chores.actor", account.pk)
    set_local("chores.household", account.household_id)
    has_app = AccountAuthenticator.objects.filter(member=account).exclude(secret=b"").exists()
    has_passkey = Passkey.objects.filter(device_id=account.pk).exists()
    choices = child_modes(account)
    set_local("chores.household", request.user.household_id)
    set_local("chores.actor", request.user.pk)
    if request.method == "POST":
        selected = request.POST.get("member")
        if selected == str(account.pk):
            request.session.pop("child_mode", None)
        else:
            member_id = next((pk for pk, _, _ in choices if str(pk) == selected), None)
            if member_id is None:
                raise PermissionDenied
            request.session["child_mode"] = member_id
        return redirect("home")
    pending = (Member.objects.filter(household_id=request.user.household_id, role="child", is_active=True,
                                     leave_requested_at__isnull=False) if request.user.is_parent else [])
    return render(request, "chores/family_modes.html", {"account": account, "choices": choices, "pending": pending,
                                                        "has_app": has_app, "has_passkey": has_passkey})


class ConfirmationCode(forms.Form):
    code = forms.RegexField(label="メールの確認コード", regex=r"^[0-9]{6}$", max_length=6,
                           widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}))


def record_departure(child, actor, approve):
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.child_departure(%s,%s)", [child.pk, approve])
            if not cursor.fetchone()[0]:
                raise PermissionDenied
    elif approve:
        child.left_at = timezone.now()
        child.is_active = False
        child.leave_approved_by = actor
        child.save(update_fields=["left_at", "is_active", "leave_approved_by"])
    elif not child.leave_requested_at:
        child.leave_requested_at = timezone.now()
        child.save(update_fields=["leave_requested_at"])


@login_required
@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def departure(request, pk, approve=False):
    actor = request.user
    if approve:
        require_parent(actor)
    elif actor.is_parent or actor.pk != pk:
        raise PermissionDenied
    child = get_object_or_404(Member.objects.select_for_update(), pk=pk, household_id=actor.household_id,
                              is_active=True, role="child")
    if approve and (not child.leave_requested_at or child.login_owner_id == actor.pk):
        raise Http404
    purpose = f"departure:{child.pk}:{'approve' if approve else 'request'}"
    account = request.account
    proof = request.session.get("departure_proof", {})
    form = ConfirmationCode(request.POST if request.method == "POST" and "code" in request.POST else None)
    if request.method == "POST":
        set_local("chores.household", account.household_id)
        set_local("chores.actor", account.pk)
        if request.POST.get("send") == "1":
            nonce = send_challenge(account, purpose)
            if nonce:
                request.session["departure_proof"] = {"purpose": purpose, "nonce": nonce}
                messages.success(request, "登録済みメールアドレスに確認コードを送りました。")
            else:
                messages.error(request, "送信できませんでした。1分以上待って再度お試しください。")
            return redirect(request.path)
        if form.is_valid():
            valid = proof.get("purpose") == purpose and verify_challenge(account, purpose, proof.get("nonce"), form.cleaned_data["code"])
            if valid:
                set_local("chores.household", actor.household_id)
                set_local("chores.actor", actor.pk)
                record_departure(child, actor, approve)
                request.session.pop("departure_proof", None)
                messages.success(request, "退会を承認しました。" if approve else "この家庭の親に退会を申請しました。")
                return redirect("family_modes")
            form.add_error("code", "コードまたは有効期限を確認してください。")
    return render(request, "chores/departure.html", {"form": form, "child": child, "approve": approve,
                                                     "sent": proof.get("purpose") == purpose})
