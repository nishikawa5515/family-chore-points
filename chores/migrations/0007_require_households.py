from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("chores", "0006_households")]
    operations = [
        *[migrations.AlterField(model_name=model, name="household", field=models.ForeignKey(
            to="chores.household", on_delete=django.db.models.deletion.PROTECT))
          for model in ("member", "chore", "invitation")],
        migrations.AddConstraint(model_name="member", constraint=models.UniqueConstraint(
            fields=["household"], condition=models.Q(role="parent"), name="one_parent_per_household")),
    ]
