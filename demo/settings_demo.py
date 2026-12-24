"""Read-only Signal Garden demo."""

from settings_local import *  # noqa: F403

PLAYTESTS_LOCAL_ONLY = False
PLAYTESTS_OPERATOR_NAME = "DEMO — synthetic data"
MIDDLEWARE = ["demo_guard.DemoGuard", *MIDDLEWARE]  # noqa: F405
