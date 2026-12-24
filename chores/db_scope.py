"""Transaction-local request scope for the PostgreSQL web role."""
from django.db import connection, transaction


def set_local(setting, value):
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config(%s, %s, true)", [setting, str(value) if value is not None else ""])


def household_for(kind, identifier):
    # These narrowly scoped, owner-defined lookups return a single household ID.
    queries = {
        "member": "SELECT public.household_for_member(%s)",
        "email": "SELECT public.household_for_email(%s)",
        "invite": "SELECT public.household_for_invite(%s)",
    }
    with connection.cursor() as cursor:
        cursor.execute(queries[kind], [identifier])
        return cursor.fetchone()[0]


def bind_household(kind, identifier):
    if connection.vendor == "postgresql":
        household = household_for(kind, identifier) if identifier is not None else None
        set_local("chores.household", household)


class HouseholdScopeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if connection.vendor != "postgresql":
            return self.get_response(request)
        with transaction.atomic():
            member_id = request.session.get("_auth_user_id")
            bind_household("member", member_id)
            set_local("chores.actor", member_id)
            response = self.get_response(request)
            if response.status_code >= 500:
                transaction.set_rollback(True)
            return response


def verify_web_role():
    """Refuse production traffic if PostgreSQL would bypass the request policies."""
    from django.core.exceptions import ImproperlyConfigured

    tables = ["chores_passkey", "chores_passkeychallenge", "chores_household", "chores_member", "chores_invitation", "chores_chore",
              "chores_mailchallenge", "chores_parentsignup", "chores_accountauthenticator", "chores_report", "chores_award", "chores_settlement", "django_session"]
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb)
               AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member = pg_roles.oid)
               AND (SELECT bool_and(row_security_active(('public.' || name)::regclass))
                    FROM unnest(%s::text[]) AS protected(name))
            FROM pg_roles WHERE rolname = current_user
        """, [tables])
        if not cursor.fetchone()[0]:
            raise ImproperlyConfigured("本番Webには行レベルセキュリティが有効な専用DBロールが必要です。")
