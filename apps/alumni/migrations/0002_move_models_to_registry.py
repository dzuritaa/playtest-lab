"""Remove the old model state only after every foreign key targets registry."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("alumni", "0001_initial"),
        ("playtests", "0002_run_stream_state"),
    ]
    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.DeleteModel(name="Project"),
                migrations.DeleteModel(name="Studio"),
            ]
        ),
    ]
