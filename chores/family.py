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
from .models import AccountAuthenticator, Household, Member, Passkey
from .views import require_parent


def child_modes(account):
    if not account.is_parent:
        return []
    if connection.vendor == "postgresql":
        # The caller has already bound the authenticated account as actor.
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM public.child_modes_for_actor()")
            return cursor.fetchall()
    children = account.child_modes.filter(is_active=True).select_related("household").order_by("pk")
    result = []
    for child in children:
        label = child.household.name
        if not label:
            parent = Member.objects.get(household_id=child.household_id, role="parent")
            label = f"{parent.label}さんの家庭"
        result.append((child.pk, child.household_id, label))
    return result


class FamilyProfileForm(forms.Form):
    display_name = forms.CharField(label="この家庭での表示名", max_length=80)
    family_name = forms.CharField(label="家庭名", max_length=80, required=False)

    def __init__(self, member, data=None):
        super().__init__(data, initial={"display_name": member.label, "family_name": member.household.name})
        if not member.is_parent:
            self.fields.pop("family_name")


@transaction.atomic
def save_family_profile(member, display_name, family_name=None):
    if family_name is not None and not member.is_parent:
        raise PermissionDenied
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT public.save_family_profile(%s,%s)", [display_name, family_name])
            if not cursor.fetchone()[0]:
                raise PermissionDenied
    else:
        if not Member.objects.filter(pk=member.pk, household_id=member.household_id, is_active=True).update(first_name=display_name):
            raise PermissionDenied
        if family_name is not None:
            Household.objects.filter(pk=member.household_id).update(name=family_name)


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
        for member_id, family_id, family_label in child_modes(account):
            if member_id == selected:
                set_local("chores.household", family_id)
                members = Member.objects.filter(pk=selected, login_owner_id=account.pk, is_active=True, role="child")
                if request.method == "POST":
                    members = members.select_for_update()
                child = members.first()
                if child:
                    set_local("chores.actor", child.pk)
                    request.user = child
                    request.mode_family = family_label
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
    family_label = parent.household.name or f"{parent.label}さんの家庭"
    if request.method == "POST":
        child = Member(login_owner_id=account.pk, household_id=invite.household_id, role="child",
                       username="family-" + uuid4().hex, first_name=account.label)
        child.set_unusable_password()
        child.save()
        invite.delete()
        request.session["child_mode"] = child.pk
        messages.success(request, f"{family_label}に子どもとして参加しました。")
        return redirect("home")
    return render(request, "chores/accept_mode.html", {"family_label": family_label})


@login_required
@never_cache
@sensitive_post_parameters("code")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def modes(request):
    account = request.account
    set_local("chores.actor", account.pk)
    set_local("chores.household", account.household_id)
    has_app = AccountAuthenticator.objects.filter(member=account).exclude(secret=b"").exists()
    has_passkey = Passkey.objects.filter(device_id=account.pk).exists()
    own_family_name = account.household.name
    choices = child_modes(account)
    set_local("chores.household", request.user.household_id)
    set_local("chores.actor", request.user.pk)
    editing = request.method == "POST" and request.POST.get("action") == "profile"
    profile_form = FamilyProfileForm(request.user, request.POST if editing else None)
    if editing:
        if request.POST.get("profile") != str(request.user.pk) or (not request.user.is_parent and "family_name" in request.POST):
            raise PermissionDenied
        if profile_form.is_valid():
            save_family_profile(request.user, profile_form.cleaned_data["display_name"], profile_form.cleaned_data.get("family_name"))
            messages.success(request, "この家庭の設定を保存しました。")
            return redirect("family_modes")
    elif request.method == "POST" and "member" in request.POST:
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
    context = {"account": account, "choices": choices, "pending": pending, "own_family_name": own_family_name,
               "profile_form": profile_form, "has_app": has_app, "has_passkey": has_passkey,
               "email_registered": bool(account.email and not account.needs_email_check)}
    if request.user.pk == account.pk and request.session.get("verified_device") and not editing:
        from .mfa import security_controls
        return security_controls(request, account_context=context)
    if request.method == "POST" and not editing:
        raise PermissionDenied
    return render(request, "chores/family_modes.html", context)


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
