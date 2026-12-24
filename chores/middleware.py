from django.conf import settings
from django.shortcuts import redirect


class EmailVerificationMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        if (settings.VERIFY_EXISTING_EMAIL and request.user.is_authenticated
                and request.user.needs_email_check and request.resolver_match.url_name not in
                {"check_account_email", "confirm_email", "join", "logout", "login"}):
            if request.resolver_match.url_name == "security" and (
                    request.method == "GET" or request.POST.get("action") in {"email_start", "email_confirm", "later"}):
                return None
            return redirect("check_account_email")
        return None
