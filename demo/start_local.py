"""Start a private local workspace for Unity connection tests."""

import os
from pathlib import Path

import django
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command

django.setup()
if Path("/demo-state/paths.json").exists() or settings.SETTINGS_MODULE != "settings_local":
    raise RuntimeError("Use the separate playtest-lab-local Compose project for local tests.")

call_command("migrate", interactive=False)
users = get_user_model().objects
if not users.exists():
    users.create_superuser("local", password=settings.DEMO_CREDENTIALS["operator"])
call_command("playtest_maintenance", once=True)
print("\nLOCAL · Synthetic tests only / Solo pruebas con datos ficticios", flush=True)
print("http://127.0.0.1:8000/playtests/", flush=True)
owner = users.filter(username="local").first()
if owner and owner.check_password(settings.DEMO_CREDENTIALS["operator"]):
    print(f"Login / Acceso: local / {settings.DEMO_CREDENTIALS['operator']}\n", flush=True)
os.execvp("gunicorn", ["gunicorn", "config.wsgi:application", "-c", "config/gunicorn.conf.py"])
