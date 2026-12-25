from django.contrib.auth.views import LogoutView
from django.urls import path

from chores import accounts, family, mfa, passkeys, views
from chores.models import Report

urlpatterns = [
    path("login/", mfa.start_login, name="login"),
    path("signup/code/", accounts.signup_code, name="signup_code"),
    path("signup/", accounts.signup, name="signup"),
    path("family/modes/", family.modes, name="family_modes"),
    path("family/leave/<int:pk>/", family.departure, name="request_leave"),
    path("family/leave/<int:pk>/approve/", family.departure, {"approve": True}, name="approve_leave"),
    path("family/invite/", accounts.invite_child, name="invite_child"),
    path("family/invite/next/", accounts.invite_next, name="invite_next"),
    path("family/verify/", accounts.check_account_email, name="check_account_email"),
    path("join/confirm/<str:token>/", accounts.confirm_email, name="confirm_email"),
    path("join/<str:token>/", accounts.join, name="join"),
    path("login/second-factor/", mfa.second_factor, name="second_factor"),
    path("account/security/passkey/", passkeys.register, name="register_passkey"),
    path("account/security/", mfa.security, name="security"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("", views.home, name="home"),
    path("history/", views.history, name="history"),
    path("chores/", views.catalog, name="catalog"),
    path("chores/new/", views.edit_chore, name="new_chore"),
    path("chores/<int:pk>/edit/", views.edit_chore, name="edit_chore"),
    path("chores/<int:pk>/report/", views.report, name="report"),
    path("reports/<int:pk>/approve/", views.approve_report, name="approve"),
    path("reports/<int:pk>/return/", views.finish_report, {"ending": Report.End.RETURNED}, name="return_report"),
    path("reports/<int:pk>/withdraw/", views.finish_report, {"ending": Report.End.WITHDRAWN}, name="withdraw"),
    path("reports/<int:pk>/revoke/", views.finish_report, {"ending": Report.End.REVOKED}, name="revoke"),
    path("settlements/", views.settlements, name="settlements"),
    path("settlements/<int:pk>/paid/", views.mark_paid, name="mark_paid"),
]
