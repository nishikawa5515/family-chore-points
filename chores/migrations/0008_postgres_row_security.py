from django.db import migrations


SCOPE = "NULLIF(current_setting('chores.household', true), '')::bigint"
ACTOR = "NULLIF(current_setting('chores.actor', true), '')::bigint"
SESSION = "NULLIF(current_setting('chores.session_key', true), '')"
INVITE = "NULLIF(current_setting('chores.confirmed_invite', true), '')::uuid"

# Related-table subqueries themselves run under the caller's row policies.
PARENT = f"EXISTS (SELECT 1 FROM public.chores_member m WHERE m.id = {ACTOR} AND m.role = 'parent' AND m.is_active)"
MEMBER = "EXISTS (SELECT 1 FROM public.chores_member m WHERE m.id = child_id AND m.role = 'child')"
TASK = "EXISTS (SELECT 1 FROM public.chores_chore t WHERE t.id = chore_id)"
REPORT = "EXISTS (SELECT 1 FROM public.chores_report r WHERE r.id = report_id)"
SAME_HOUSEHOLD = f"household_id = {SCOPE}"
POLICIES = {
    "chores_household": {"SELECT": (f"id = {SCOPE}", None), "UPDATE": (f"id = {SCOPE}", "false")},
    "chores_member": {
        "SELECT": (SAME_HOUSEHOLD, None),
        "UPDATE": (SAME_HOUSEHOLD, SAME_HOUSEHOLD),
        "INSERT": (None, f"""{SAME_HOUSEHOLD} AND NOT is_superuser AND NOT is_staff AND EXISTS (
            SELECT 1 FROM public.chores_invitation i WHERE i.nonce = {INVITE}
            AND i.household_id = chores_member.household_id AND i.role = chores_member.role
            AND lower(i.email) = lower(chores_member.email))"""),
    },
    "chores_invitation": {
        "SELECT": (SAME_HOUSEHOLD, None),
        "INSERT": (None, f"{SAME_HOUSEHOLD} AND role = 'child' AND {PARENT}"),
        "UPDATE": (SAME_HOUSEHOLD, SAME_HOUSEHOLD),
        "DELETE": (f"{SAME_HOUSEHOLD} AND nonce = {INVITE}", None),
    },
    "chores_chore": {
        "SELECT": (SAME_HOUSEHOLD, None),
        "INSERT": (None, f"{SAME_HOUSEHOLD} AND {PARENT}"),
        # Children also lock their chore with SELECT FOR UPDATE during submission.
        "UPDATE": (SAME_HOUSEHOLD, f"{SAME_HOUSEHOLD} AND {PARENT}"),
    },
    "chores_report": {
        "SELECT": (MEMBER, None),
        "INSERT": (None, f"{MEMBER} AND {TASK} AND child_id = {ACTOR}"),
        "UPDATE": (MEMBER, f"{MEMBER} AND {TASK} AND ended_by_id = {ACTOR} AND "
                   f"((ending = 'withdrawn' AND child_id = {ACTOR}) OR (ending IN ('returned','revoked') AND {PARENT}))"),
    },
    "chores_award": {
        "SELECT": (REPORT, None),
        "INSERT": (None, f"{REPORT} AND parent_id = {ACTOR} AND {PARENT}"),
    },
    "chores_settlement": {
        "SELECT": (MEMBER, None),
        "INSERT": (None, f"{MEMBER} AND paid_by_id IS NULL AND (child_id = {ACTOR} OR {PARENT})"),
        "UPDATE": (MEMBER, f"{MEMBER} AND paid_by_id = {ACTOR} AND {PARENT}"),
    },
    "django_session": {"ALL": (f"session_key = {SESSION}", f"session_key = {SESSION}")},
}

LOOKUPS = {
    "member": ("bigint", "chores_member", "id = $1"),
    "email": ("text", "chores_member", "upper(email::text) = upper($1)"),
    "invite": ("uuid", "chores_invitation", "nonce = $1"),
}


def enable(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for key, (arg, table, condition) in LOOKUPS.items():
        fn = f"public.household_for_{key}({arg})"
        schema_editor.execute(f"""CREATE FUNCTION {fn} RETURNS bigint
            LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
            AS $$ SELECT household_id FROM public.{table} WHERE {condition} $$""")
        schema_editor.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
    for table, policies in POLICIES.items():
        schema_editor.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
        for command, (using, check) in policies.items():
            query = f"CREATE POLICY household_{command.lower()} ON public.{table} FOR {command}"
            if using:
                query += f" USING ({using})"
            if check:
                query += f" WITH CHECK ({check})"
            schema_editor.execute(query)


def disable(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    for table, policies in POLICIES.items():
        for command in policies:
            schema_editor.execute(f"DROP POLICY household_{command.lower()} ON public.{table}")
        schema_editor.execute(f"ALTER TABLE public.{table} DISABLE ROW LEVEL SECURITY")
    for key, (arg, _, _) in LOOKUPS.items():
        schema_editor.execute(f"DROP FUNCTION public.household_for_{key}({arg})")


class Migration(migrations.Migration):
    dependencies = [("chores", "0007_require_households"), ("sessions", "0001_initial")]
    operations = [migrations.RunPython(enable, disable)]
