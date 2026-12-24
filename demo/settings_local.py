"""Loopback-only defaults shared by the local workspace and the read-only demo."""

import json
import os
from pathlib import Path

DEMO_CREDENTIALS = json.loads(Path("/demo-state/credentials.json").read_text())
# Explicit values also prevent host .env/production origins from entering the demo.
os.environ.update(
    DJANGO_ENV="demo",
    DJANGO_DEBUG="false",
    DJANGO_SECRET_KEY=DEMO_CREDENTIALS["django"],
    DJANGO_ALLOWED_HOSTS="127.0.0.1,localhost",
    PUBLIC_BASE_URL="http://127.0.0.1:8000",
    DJANGO_CSRF_TRUSTED_ORIGINS="",
    DATABASE_URL=f"postgres://demo:{DEMO_CREDENTIALS['postgres']}@db:5432/playtest_demo",
    DJANGO_SECURE_SSL_REDIRECT="false",
    DJANGO_SESSION_COOKIE_SECURE="false",
    DJANGO_CSRF_COOKIE_SECURE="false",
    DJANGO_SECURE_HSTS_SECONDS="0",
    DJANGO_SECURE_PROXY_SSL_HEADER="",
    PLAYTESTS_ALLOWED_ORIGINS="",
    PLAYTESTS_COLLECTION_ENABLED="true",
    PLAYTESTS_ADAPTER_REGISTRIES="",
    PLAYTESTS_OPERATOR_NAME="Playtest Lab (local)",
    PLAYTESTS_OPERATOR_CONTACT="",
)

from config.settings import *  # noqa: E402,F403

# Same-origin referrers let browser login forms pass CSRF on local HTTP.
SECURE_REFERRER_POLICY = "same-origin"
PLAYTESTS_LOCAL_ONLY = True
