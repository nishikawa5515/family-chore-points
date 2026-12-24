from django.db import migrations


def update_choices(schema_editor, use_family_name):
    label = "coalesce(nullif(p.first_name,''), p.username)"
    if use_family_name:
        label = f"coalesce(nullif(h.name,''), {label} || 'さんの家庭')"
    schema_editor.execute(f"""
        CREATE OR REPLACE FUNCTION public.child_modes_for_actor()
        RETURNS TABLE(member_id bigint, family_id bigint, parent_name text)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
         SELECT m.id, m.household_id, ({label})::text FROM public.chores_member m
         JOIN public.chores_member p ON p.household_id=m.household_id AND p.role='parent'
         JOIN public.chores_household h ON h.id=m.household_id
         WHERE m.is_active AND m.role='child'
         AND m.login_owner_id=nullif(current_setting('chores.actor',true),'')::bigint ORDER BY m.id
        $$""")


def enable(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    update_choices(schema_editor, True)
    schema_editor.execute("""
        CREATE FUNCTION public.save_family_profile(display_name text, family_name text) RETURNS boolean
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        DECLARE actor bigint := nullif(current_setting('chores.actor',true),'')::bigint;
                family bigint := nullif(current_setting('chores.household',true),'')::bigint;
        BEGIN
          IF display_name IS NULL OR length(trim(display_name)) NOT BETWEEN 1 AND 80
             OR length(family_name) > 80 THEN RETURN false; END IF;
          UPDATE public.chores_member SET first_name=trim(display_name)
            WHERE id=actor AND household_id=family AND is_active AND (family_name IS NULL OR role='parent');
          IF NOT FOUND THEN RETURN false; END IF;
          IF family_name IS NOT NULL THEN
            UPDATE public.chores_household SET name=trim(family_name) WHERE id=family;
          END IF;
          RETURN true;
        END $$;
        REVOKE ALL ON FUNCTION public.save_family_profile(text,text) FROM PUBLIC;
    """)


def disable(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("DROP FUNCTION public.save_family_profile(text,text)")
        update_choices(schema_editor, False)


class Migration(migrations.Migration):
    dependencies = [("chores", "0016_household_name")]
    operations = [migrations.RunPython(enable, disable)]
