from django.db import migrations, models
import django.db.models.deletion


def assign_original_household(apps, schema_editor):
    database = schema_editor.connection.alias
    household = apps.get_model("chores", "Household").objects.using(database).create(code="home")
    for model in ("Member", "Chore", "Invitation"):
        apps.get_model("chores", model).objects.using(database).update(household_id=household.pk)


def household_field(*, null=False):
    return models.ForeignKey(to="chores.household", on_delete=django.db.models.deletion.PROTECT, null=null)


class Migration(migrations.Migration):
    dependencies = [("chores", "0005_unique_member_login_email")]
    operations = [
        migrations.CreateModel(name="Household", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("code", models.SlugField(unique=True)),
        ]),
        *[migrations.AddField(model_name=model, name="household", field=household_field(null=True))
          for model in ("member", "chore", "invitation")],
        migrations.RunPython(assign_original_household, migrations.RunPython.noop),
    ]
