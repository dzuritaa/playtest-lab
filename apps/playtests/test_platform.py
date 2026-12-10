"""Tests for fail-closed settings, Gunicorn logging config, and app boundaries."""

import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config.settings import (
    DEFAULT_MAINTENANCE_MAX_AGE_MINUTES,
    default_csrf_trusted_origins,
    parse_proxy_ssl_header,
    resolve_maintenance_max_age,
    resolve_secret_key,
    should_read_dotenv,
)

REPO_ROOT = Path(settings.BASE_DIR)
STRONG_TEST_KEY = "prod-test-key-0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _clean_env(**overrides):
    base = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "DJANGO_SETTINGS_MODULE": "config.settings",
    }
    base.update(overrides)
    return base


class PlatformSettingsTests(SimpleTestCase):
    def test_secret_key_fails_closed_outside_debug(self):
        for bad_key in (
            "",
            "   ",
            "short-key",
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "dev-insecure-playtest-lab-key-change-in-production",
            "replace-with-a-long-random-secret-key-0123456789",
            "some-long-key-with-change-me-marker-0123456789abcdef",
        ):
            with self.subTest(bad_key=bad_key), self.assertRaises(ImproperlyConfigured):
                resolve_secret_key(bad_key, debug=False, testing=False)

        self.assertEqual(resolve_secret_key(STRONG_TEST_KEY, debug=False, testing=False), STRONG_TEST_KEY)
        self.assertTrue(resolve_secret_key("", debug=True, testing=False))

    def test_dotenv_is_only_read_in_development(self):
        self.assertFalse(should_read_dotenv({}))
        self.assertFalse(should_read_dotenv({"DJANGO_ENV": "production"}))
        self.assertFalse(should_read_dotenv({"DJANGO_ENV": "production", "DJANGO_DEBUG": "true"}))
        self.assertTrue(should_read_dotenv({"DJANGO_ENV": "development"}))
        self.assertTrue(should_read_dotenv({"DJANGO_DEBUG": "true"}))

    def test_maintenance_max_age_defaults_nonzero_when_collection_enabled(self):
        self.assertEqual(resolve_maintenance_max_age("", collection_enabled=True), DEFAULT_MAINTENANCE_MAX_AGE_MINUTES)
        self.assertGreater(DEFAULT_MAINTENANCE_MAX_AGE_MINUTES, 0)
        self.assertEqual(resolve_maintenance_max_age("", collection_enabled=False), 0)
        self.assertEqual(resolve_maintenance_max_age("720", collection_enabled=True), 720)
        self.assertEqual(resolve_maintenance_max_age("0", collection_enabled=True), 0)

    def test_proxy_ssl_header_and_csrf_defaults(self):
        self.assertIsNone(parse_proxy_ssl_header(""))
        self.assertEqual(parse_proxy_ssl_header("HTTP_X_FORWARDED_PROTO,https"), ("HTTP_X_FORWARDED_PROTO", "https"))
        with self.assertRaises(ImproperlyConfigured):
            parse_proxy_ssl_header("HTTP_X_FORWARDED_PROTO")
        self.assertEqual(
            default_csrf_trusted_origins("https://playtests.example.com/subpath"),
            ["https://playtests.example.com"],
        )
        self.assertEqual(default_csrf_trusted_origins("http://localhost:8000"), [])

    def test_production_defaults_and_deploy_check_pass_in_clean_process(self):
        probe = (
            "import json, django; django.setup(); from django.conf import settings; "
            "print(json.dumps({"
            "'debug': settings.DEBUG, "
            "'ssl_redirect': settings.SECURE_SSL_REDIRECT, "
            "'session_secure': settings.SESSION_COOKIE_SECURE, "
            "'csrf_secure': settings.CSRF_COOKIE_SECURE, "
            "'hsts': settings.SECURE_HSTS_SECONDS, "
            "'hsts_subdomains': settings.SECURE_HSTS_INCLUDE_SUBDOMAINS, "
            "'hsts_preload': settings.SECURE_HSTS_PRELOAD, "
            "'proxy_header': list(settings.SECURE_PROXY_SSL_HEADER), "
            "'csrf_origins': settings.CSRF_TRUSTED_ORIGINS, "
            "'static_backend': settings.STORAGES['staticfiles']['BACKEND'], "
            "'operator_name': settings.PLAYTESTS_OPERATOR_NAME, "
            "'maintenance_max_age': settings.MAINTENANCE_MAX_AGE_MINUTES, "
            "}))"
        )
        prod_env = _clean_env(
            DJANGO_ENV="production",
            DJANGO_SECRET_KEY=STRONG_TEST_KEY,
            DJANGO_ALLOWED_HOSTS="playtests.example.com",
            PUBLIC_BASE_URL="https://playtests.example.com",
            PLAYTESTS_COLLECTION_ENABLED="true",
        )
        result = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=REPO_ROOT,
            env=prod_env,
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(result.stdout)
        self.assertFalse(data["debug"])
        self.assertTrue(data["ssl_redirect"])
        self.assertTrue(data["session_secure"])
        self.assertTrue(data["csrf_secure"])
        self.assertEqual(data["hsts"], 31536000)
        self.assertTrue(data["hsts_subdomains"])
        self.assertTrue(data["hsts_preload"])
        self.assertEqual(data["proxy_header"], ["HTTP_X_FORWARDED_PROTO", "https"])
        self.assertEqual(data["csrf_origins"], ["https://playtests.example.com"])
        self.assertEqual(data["static_backend"], "whitenoise.storage.CompressedManifestStaticFilesStorage")
        self.assertEqual(data["operator_name"], "Playtest Lab operator")
        self.assertEqual(data["maintenance_max_age"], DEFAULT_MAINTENANCE_MAX_AGE_MINUTES)

        deploy_check = subprocess.run(
            [sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"],
            cwd=REPO_ROOT,
            env=prod_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(deploy_check.returncode, 0, deploy_check.stdout + deploy_check.stderr)

    def test_missing_secret_key_fails_startup_in_clean_process(self):
        result = subprocess.run(
            [sys.executable, "manage.py", "check"],
            cwd=REPO_ROOT,
            env=_clean_env(),
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stderr)

    def test_gunicorn_config_wires_privacy_filter_and_proxy_limits(self):
        from copy import deepcopy
        import logging.config

        spec = importlib.util.spec_from_file_location("gunicorn_conf", REPO_ROOT / "config" / "gunicorn.conf.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertGreater(module.timeout, 0)
        self.assertEqual(module.forwarded_allow_ips, "127.0.0.1")
        self.assertEqual(module.accesslog, "-")
        self.assertEqual(
            module.logconfig_dict["filters"]["playtest_privacy"]["()"],
            "apps.playtests.log_filters.PlaytestPrivacyFilter",
        )
        for handler_name in ("access_console", "error_console"):
            self.assertIn("playtest_privacy", module.logconfig_dict["handlers"][handler_name]["filters"])
        # Validate that Gunicorn's dictConfig actually loads cleanly.
        logging.config.dictConfig(deepcopy(module.logconfig_dict))
        # Restore Django's configured LOGGING after verifying Gunicorn's dictConfig.
        logging.config.dictConfig(settings.LOGGING)

    def test_core_app_never_imports_playtests(self):
        core_dir = REPO_ROOT / "apps" / "core"
        for path in core_dir.rglob("*.py"):
            tree = ast.parse(path.read_text(), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name.startswith("apps.playtests"),
                            f"{path} imports {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(
                        node.module.startswith("apps.playtests"),
                        f"{path} imports from {node.module}",
                    )
