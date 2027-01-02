"""Migrate, seed an empty demo database once, then serve the read-only panel."""

import importlib.util
import json
import os
from pathlib import Path
import uuid

import django
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, transaction
from django.test import override_settings

django.setup()

from apps.playtests.models import PlaytestProject, PlaytestRound  # noqa: E402

folder = Path("/demo-state")
call_command("migrate", interactive=False)
spec = importlib.util.spec_from_file_location("demo_seed", Path(__file__).resolve().with_name("seed.py"))
assert spec and spec.loader
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
if not (folder / "paths.json").exists():
    # Migrations create permissions/content types; every other table must be empty.
    with connection.cursor() as cursor:
        for table in connection.introspection.table_names():
            if table in {"django_migrations", "django_content_type", "auth_permission"}:
                continue
            cursor.execute(f"SELECT 1 FROM {connection.ops.quote_name(table)} LIMIT 1")
            if cursor.fetchone():
                raise RuntimeError("Refusing to seed a nonempty DB. Reset only this demo with down -v.")
    with (
        transaction.atomic(),
        override_settings(MIDDLEWARE=[m for m in settings.MIDDLEWARE if m != "demo_guard.DemoGuard"]),
    ):
        module.seed(folder, operator_password=settings.DEMO_CREDENTIALS["operator"])

metadata = json.loads((folder / "paths.json").read_text())
if (
    list(PlaytestProject.objects.values_list("pk", flat=True)) != [uuid.UUID(metadata["project"])]
    or set(map(str, PlaytestRound.objects.values_list("pk", flat=True))) != {metadata["active"], metadata["paused"]}
    or PlaytestRound.objects.filter(is_test=False).exists()
    or get_user_model().objects.count() != 1
):
    raise RuntimeError("This is not the seeded synthetic demo DB; refusing to serve it.")
module.write_label_examples(folder)
call_command("playtest_maintenance", once=True)
print("\nDEMO — synthetic data. Local evaluation only; panel is read-only.", flush=True)
print("Open http://127.0.0.1:8000/playtests/", flush=True)
print(f"Public data label: http://127.0.0.1:8000/playtests/labels/{metadata['active']}/", flush=True)
print(f"Throwaway operator: synthetic-operator / {settings.DEMO_CREDENTIALS['operator']}", flush=True)
print(
    "Send a live synthetic run: docker compose -f docker-compose.demo.yml exec web python /demo/send_batch.py\n",
    flush=True,
)
os.execvp("gunicorn", ["gunicorn", "config.wsgi:application", "-c", "config/gunicorn.conf.py"])
