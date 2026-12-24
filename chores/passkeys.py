import json
from datetime import timedelta
from secrets import token_urlsafe
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from webauthn import (base64url_to_bytes, generate_authentication_options, generate_registration_options,
                      options_to_json, verify_authentication_response, verify_registration_response)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

from .models import AccountAuthenticator, Passkey, PasskeyChallenge


def new_challenge(device):
    token = token_urlsafe(32)
    if device:
        now = timezone.now()
        PasskeyChallenge.objects.filter(device=device, expires_at__lte=now).delete()
        PasskeyChallenge.objects.create(token=token, device=device, expires_at=now + timedelta(minutes=5))
    return token


def consume(device, token):
    deleted, _ = PasskeyChallenge.objects.filter(device=device, token=token, expires_at__gt=timezone.now()).delete()
    return deleted == 1


def relying_party(request):
    # Django validates the Host against ALLOWED_HOSTS, including behind the proxy.
    origin = request.build_absolute_uri("/").rstrip("/")
    return {"expected_rp_id": urlsplit(origin).hostname, "expected_origin": origin}


def assertion_options(request, token):
    options = generate_authentication_options(rp_id=relying_party(request)["expected_rp_id"],
                                               challenge=base64url_to_bytes(token),
                                               user_verification=UserVerificationRequirement.REQUIRED)
    return json.loads(options_to_json(options))


def check_assertion(request, device, token):
    if not token or not consume(device, token):
        return False
    try:
        result = json.loads(request.POST["credential"])
        key = device.passkeys.get(pk=result["id"])
        if base64url_to_bytes(result["response"]["userHandle"]) != key.user_handle.bytes:
            return False
        verified = verify_authentication_response(
            credential=result, expected_challenge=base64url_to_bytes(token), **relying_party(request),
            credential_public_key=bytes(key.public_key), credential_current_sign_count=key.sign_count,
            require_user_verification=True,
        )
    except (Passkey.DoesNotExist, WebAuthnException, ValueError, KeyError, TypeError, AttributeError):
        return False
    key.sign_count = verified.new_sign_count
    key.save(update_fields=["sign_count"])
    return True


@login_required
@never_cache
@require_POST
@transaction.atomic
def register(request):
    if request.user.pk != request.account.pk:
        raise PermissionDenied
    destination_page = "family_modes" if request.POST.get("from") == "account" else "security"
    if request.session.get("recent_login", 0) <= timezone.now().timestamp():
        return redirect(reverse("login") + "?next=" + reverse(destination_page))
    device = AccountAuthenticator.objects.select_for_update().get(member=request.account)
    previous = request.session.pop("passkey_registration", None)
    if "credential" in request.POST:
        if previous and previous["version"] == str(device.version) and consume(device, previous["token"]):
            try:
                verification = verify_registration_response(
                    credential=request.POST["credential"], expected_challenge=base64url_to_bytes(previous["token"]),
                    **relying_party(request), require_user_verification=True,
                )
                with transaction.atomic():
                    Passkey.objects.create(device=device, credential_id=bytes_to_base64url(verification.credential_id),
                                           public_key=verification.credential_public_key, sign_count=verification.sign_count,
                                           user_handle=UUID(previous["handle"]))
            except (IntegrityError, WebAuthnException, ValueError, TypeError, KeyError):
                pass
            else:
                messages.success(request, "パスキーを登録しました。")
                return redirect(destination_page)
        messages.error(request, "登録を完了できませんでした。もう一度お試しください。")
        return redirect(destination_page)
    keys = list(device.passkeys.all())
    token = new_challenge(device)
    handle = keys[0].user_handle if keys else uuid4()
    options = generate_registration_options(
        rp_id=relying_party(request)["expected_rp_id"], rp_name="お手伝い通帳", user_id=handle.bytes,
        user_name=request.account.email, user_display_name=request.account.label,
        challenge=base64url_to_bytes(token),
        authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                               user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(key.pk)) for key in keys],
    )
    request.session["passkey_registration"] = {"token": token, "handle": str(handle), "version": str(device.version)}
    options_data = json.loads(options_to_json(options))
    if request.headers.get("Accept") == "application/json":
        return JsonResponse(options_data)
    return render(request, "chores/passkey.html", {"registering": True, "options": options_data})
