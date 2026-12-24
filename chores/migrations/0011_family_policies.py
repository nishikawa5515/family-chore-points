from django.db import migrations


# No cross-family helper returns credentials or accepts a client-selected parent.
SQL = """
ALTER TABLE public.chores_parentsignup ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_signup ON public.chores_parentsignup FOR ALL
 USING (email = current_setting('chores.signup_email', true))
 WITH CHECK (email = current_setting('chores.signup_email', true));

CREATE FUNCTION public.start_signup_household(ticket uuid) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE address text; family bigint;
BEGIN
 SELECT email INTO STRICT address FROM public.chores_parentsignup
 WHERE nonce = ticket AND email = current_setting('chores.signup_email', true)
 AND verification_sent_at > now() - interval '30 minutes' FOR UPDATE;
 INSERT INTO public.chores_household(code) VALUES (ticket::text) RETURNING id INTO family;
 INSERT INTO public.chores_invitation(email, role, household_id, issued_at, nonce)
 VALUES (address, 'parent', family, now(), ticket);
 RETURN family;
END $$;

CREATE FUNCTION public.eligible_invited_parent(address text, family bigint) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT EXISTS (SELECT FROM public.chores_member p WHERE lower(p.email) = lower(address)
 AND p.is_active AND p.role = 'parent' AND p.household_id <> family
 AND NOT EXISTS (SELECT FROM public.chores_member m WHERE m.login_owner_id = p.id
 AND m.household_id = family AND m.is_active))
$$;

CREATE FUNCTION public.child_modes_for_actor() RETURNS TABLE(member_id bigint, family_id bigint, parent_name text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT m.id, m.household_id, coalesce(nullif(p.first_name,''), p.username)::text
 FROM public.chores_member m JOIN public.chores_member p ON p.household_id=m.household_id AND p.role='parent'
 WHERE m.is_active AND m.role='child' AND m.login_owner_id=nullif(current_setting('chores.actor',true),'')::bigint
 ORDER BY m.id
$$;

CREATE FUNCTION public.may_link_invite(owner_id bigint, address text, family bigint) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT EXISTS (SELECT FROM public.chores_member p WHERE p.id=owner_id AND p.is_active
 AND p.id=nullif(current_setting('chores.actor',true),'')::bigint AND p.role='parent'
 AND lower(p.email)=lower(address) AND p.verified_email=lower(address) AND p.household_id<>family)
$$;
CREATE POLICY linked_child_insert ON public.chores_member FOR INSERT WITH CHECK (
 role='child' AND email='' AND NOT is_superuser AND NOT is_staff
 AND household_id=nullif(current_setting('chores.household',true),'')::bigint
 AND EXISTS (SELECT FROM public.chores_invitation i WHERE i.role='child' AND i.household_id=chores_member.household_id
 AND i.nonce=nullif(current_setting('chores.confirmed_invite',true),'')::uuid
 AND public.may_link_invite(login_owner_id,i.email, i.household_id)));

CREATE FUNCTION public.child_departure(child_id bigint, approve boolean) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE actor bigint := nullif(current_setting('chores.actor',true),'')::bigint;
        family bigint := nullif(current_setting('chores.household',true),'')::bigint;
BEGIN
 IF approve THEN
   UPDATE public.chores_member m SET is_active=false, left_at=now(), leave_approved_by_id=actor
   WHERE m.id=child_id AND m.role='child' AND m.is_active AND m.household_id=family
   AND m.leave_requested_at IS NOT NULL AND m.login_owner_id IS DISTINCT FROM actor
   AND EXISTS(SELECT FROM public.chores_member p WHERE p.id=actor AND p.role='parent' AND p.is_active AND p.household_id=family);
 ELSE
   UPDATE public.chores_member SET leave_requested_at=coalesce(leave_requested_at,now())
   WHERE id=child_id AND id=actor AND household_id=family AND role='child' AND is_active;
 END IF;
 RETURN FOUND;
END $$;
"""
FUNCTIONS = ("start_signup_household(uuid)", "eligible_invited_parent(text,bigint)", "child_modes_for_actor()",
             "may_link_invite(bigint,text,bigint)", "child_departure(bigint,boolean)")


def enable(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(SQL)
        for name in FUNCTIONS:
            schema_editor.execute(f"REVOKE ALL ON FUNCTION public.{name} FROM PUBLIC")


def disable(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("DROP POLICY linked_child_insert ON public.chores_member")
        schema_editor.execute("DROP POLICY own_signup ON public.chores_parentsignup")
        schema_editor.execute("ALTER TABLE public.chores_parentsignup DISABLE ROW LEVEL SECURITY")
        for name in FUNCTIONS:
            schema_editor.execute(f"DROP FUNCTION public.{name}")


class Migration(migrations.Migration):
    dependencies = [("chores", "0010_family_modes")]
    operations = [migrations.RunPython(enable, disable)]
