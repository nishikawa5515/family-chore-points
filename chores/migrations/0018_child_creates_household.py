from django.db import migrations


def enable(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    schema_editor.execute("""
        CREATE FUNCTION public.link_child_signup(ticket uuid, login_name text, disabled_password text, display_name text)
        RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
          child bigint := nullif(current_setting('chores.actor',true),'')::bigint;
          family bigint := nullif(current_setting('chores.household',true),'')::bigint;
          address text;
          parent bigint;
        BEGIN
          SELECT s.email INTO STRICT address FROM public.chores_parentsignup s
            JOIN public.chores_invitation i ON i.nonce=s.nonce AND i.email=s.email
            JOIN public.chores_household h ON h.id=i.household_id AND h.code=ticket::text
            WHERE s.nonce=ticket AND i.role='parent' AND h.id=family
              AND i.nonce=nullif(current_setting('chores.confirmed_invite',true),'')::uuid
              AND s.email=current_setting('chores.signup_email',true) AND s.code_digest<>''
              AND s.verification_sent_at > now()-interval '5 minutes'
              AND (s.blocked_until IS NULL OR s.blocked_until<=now())
              AND NOT EXISTS (SELECT FROM public.chores_member m WHERE m.household_id=family)
            FOR UPDATE OF s;
          UPDATE public.chores_member SET email='', verified_email='', verification_sent_at=NULL
            WHERE id=child AND role='child' AND is_active AND NOT is_superuser AND NOT is_staff
              AND login_owner_id IS NULL AND household_id<>family AND lower(email)=address
              AND left(disabled_password,1)='!';
          IF NOT FOUND THEN RAISE insufficient_privilege; END IF;
          INSERT INTO public.chores_member
            (username,password,first_name,last_name,email,verified_email,is_staff,is_superuser,is_active,
             date_joined,household_id,role)
            VALUES (login_name,disabled_password,display_name,'',address,address,false,false,true,now(),family,'parent')
            RETURNING id INTO parent;
          UPDATE public.chores_member SET login_owner_id=parent WHERE id=child;
          DELETE FROM public.chores_passkeychallenge WHERE device_id=child;
          DELETE FROM public.chores_mailchallenge WHERE member_id=child;
          UPDATE public.chores_accountauthenticator SET member_id=parent WHERE member_id=child;
          UPDATE public.chores_passkey SET device_id=parent WHERE device_id=child;
          RETURN parent;
        END $$;
        REVOKE ALL ON FUNCTION public.link_child_signup(uuid,text,text,text) FROM PUBLIC;
    """)


def disable(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("DROP FUNCTION public.link_child_signup(uuid,text,text,text)")


class Migration(migrations.Migration):
    dependencies = [("chores", "0017_family_names")]
    operations = [migrations.RunPython(enable, disable)]
