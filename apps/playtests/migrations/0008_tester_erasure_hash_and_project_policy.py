"""Add indexable erasure matching without dropping any historical telemetry."""

import hashlib

from django.db import migrations, models


def backfill(apps, schema_editor):
    Tester = apps.get_model("playtests", "PlaytestTester")
    rows = Tester.objects.using(schema_editor.connection.alias).all()
    batch = []
    for tester in rows.iterator(chunk_size=500):
        tester.erasure_hash = hashlib.sha256(f"{tester.round_id}:{tester.client_id}".encode("ascii")).hexdigest()
        batch.append(tester)
        if len(batch) == 500:
            Tester.objects.using(schema_editor.connection.alias).bulk_update(batch, ["erasure_hash"], batch_size=500)
            batch.clear()
    if batch:
        Tester.objects.using(schema_editor.connection.alias).bulk_update(batch, ["erasure_hash"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [("playtests", "0007_erasure_ledger_and_lifecycle_indexes")]

    operations = [
        migrations.AddField(
            model_name="playtesttester", name="erasure_hash",
            field=models.CharField(max_length=64, editable=False, null=True),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="playtesttester", name="erasure_hash",
            field=models.CharField(max_length=64, editable=False),
        ),
        migrations.AddIndex(
            model_name="playtesttester",
            index=models.Index(fields=["round", "erasure_hash"], name="playtest_tester_erasure"),
        ),
        migrations.AddField(
            model_name="playtestproject", name="ingestion_limits",
            field=models.JSONField(
                verbose_name="ingestion policy overrides", default=dict, blank=True,
                help_text="Optional JSON rate and budget overrides for this project; empty values use server policy.",
            ),
        ),
    ]
