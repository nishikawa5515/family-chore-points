from django.contrib.auth.hashers import make_password
from django.db import migrations, models


def upgrade(apps, schema_editor):
    # Password authentication is removed. Invalidate old password-based sessions too.
    apps.get_model("chores", "AccountAuthenticator").objects.exclude(secret=b"").update(require_both=True)
    members = apps.get_model("chores", "Member")
    members.objects.exclude(password__startswith="!").update(password=make_password(None))
    if schema_editor.connection.vendor == "postgresql":
        scope = "member_id=nullif(current_setting('chores.actor',true),'')::bigint AND EXISTS (SELECT FROM public.chores_member m WHERE m.id=member_id AND m.is_active AND m.login_owner_id IS NULL)"
        schema_editor.execute("DROP POLICY own_device ON public.chores_accountauthenticator")
        schema_editor.execute(f"CREATE POLICY own_device ON public.chores_accountauthenticator USING ({scope}) WITH CHECK ({scope})")


class Migration(migrations.Migration):
    dependencies = [("chores", "0011_family_policies")]
    operations = [
        migrations.RenameModel("ParentAuthenticator", "AccountAuthenticator"),
        migrations.AddField("accountauthenticator", "require_both", models.BooleanField(default=False)),
        migrations.AddField("accountauthenticator", "offered", models.BooleanField(default=False)),
        migrations.RunPython(upgrade),
    ]
