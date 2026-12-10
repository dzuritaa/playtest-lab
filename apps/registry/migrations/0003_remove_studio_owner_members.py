from django.db import migrations


class Migration(migrations.Migration):
    """Drop the GTC extraction leftovers: studio owner and members never granted access here."""

    dependencies = [
        ("registry", "0002_alter_studio_owner"),
    ]

    operations = [
        migrations.RemoveField(model_name="studio", name="members"),
        migrations.RemoveField(model_name="studio", name="owner"),
    ]
