"""Tests for fail-closed settings, Gunicorn logging config, and app boundaries."""

import ast
from datetime import timedelta
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest

from django.conf import settings
from django.core.checks import Tags, run_checks
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from config.settings import (
    CONTENT_SECURITY_POLICY,
    DEFAULT_DB_CONN_MAX_AGE,
    DEFAULT_DB_LOCK_TIMEOUT_MS,
    DEFAULT_DB_STATEMENT_TIMEOUT_MS,
    DEFAULT_MAINTENANCE_MAX_AGE_MINUTES,
    configure_database,
    default_csrf_trusted_origins,
    parse_adapter_registries,
    parse_ingestion_limits,
    parse_non_negative_int,
    parse_proxy_ssl_header,
    resolve_csrf_trusted_origins,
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

    def test_maintenance_max_age_validation_and_defaults(self):
        self.assertEqual(resolve_maintenance_max_age(""), DEFAULT_MAINTENANCE_MAX_AGE_MINUTES)
        self.assertEqual(resolve_maintenance_max_age(None), DEFAULT_MAINTENANCE_MAX_AGE_MINUTES)
        self.assertGreater(DEFAULT_MAINTENANCE_MAX_AGE_MINUTES, 0)
        self.assertEqual(resolve_maintenance_max_age("720"), 720)
        self.assertEqual(resolve_maintenance_max_age("0"), 0)
        for bad in ("-1", "-60", "abc", "1.5", True):
            with self.subTest(bad=bad), self.assertRaises(ImproperlyConfigured):
                resolve_maintenance_max_age(bad)
        bad_env = _clean_env(
            DJANGO_ENV="production",
            DJANGO_SECRET_KEY=STRONG_TEST_KEY,
            DJANGO_ALLOWED_HOSTS="playtests.example.com",
            PUBLIC_BASE_URL="https://playtests.example.com",
            MAINTENANCE_MAX_AGE_MINUTES="-5",
        )
        result = subprocess.run(
            [sys.executable, "manage.py", "check"],
            cwd=REPO_ROOT,
            env=bad_env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stderr)

    def test_database_persistence_and_web_timeouts_configuration(self):
        pg = configure_database(
            {"ENGINE": "django.db.backends.postgresql", "NAME": "db", "OPTIONS": {"options": "-c timezone=UTC"}},
            conn_max_age=DEFAULT_DB_CONN_MAX_AGE,
            lock_timeout_ms=DEFAULT_DB_LOCK_TIMEOUT_MS,
            statement_timeout_ms=DEFAULT_DB_STATEMENT_TIMEOUT_MS,
        )
        self.assertEqual(pg["CONN_MAX_AGE"], DEFAULT_DB_CONN_MAX_AGE)
        self.assertTrue(pg["CONN_HEALTH_CHECKS"])
        self.assertIn("-c timezone=UTC", pg["OPTIONS"]["options"])
        self.assertIn(f"-c lock_timeout={DEFAULT_DB_LOCK_TIMEOUT_MS}", pg["OPTIONS"]["options"])
        self.assertIn(f"-c statement_timeout={DEFAULT_DB_STATEMENT_TIMEOUT_MS}", pg["OPTIONS"]["options"])

        sqlite = configure_database(
            {"ENGINE": "django.db.backends.sqlite3", "NAME": "db.sqlite3"},
            conn_max_age=60,
            lock_timeout_ms=2000,
            statement_timeout_ms=10000,
        )
        self.assertNotIn("CONN_MAX_AGE", sqlite)
        self.assertNotIn("OPTIONS", sqlite)

        for bad in ("-1", "invalid", "3.14"):
            with self.subTest(bad=bad), self.assertRaises(ImproperlyConfigured):
                parse_non_negative_int(bad, name="DJANGO_CONN_MAX_AGE", default=60)

    def test_proxy_ssl_header_csrf_and_ingestion_limits_parsing(self):
        self.assertIsNone(parse_proxy_ssl_header(""))
        self.assertEqual(parse_proxy_ssl_header("HTTP_X_FORWARDED_PROTO,https"), ("HTTP_X_FORWARDED_PROTO", "https"))
        with self.assertRaises(ImproperlyConfigured):
            parse_proxy_ssl_header("HTTP_X_FORWARDED_PROTO")
        self.assertEqual(
            default_csrf_trusted_origins("https://playtests.example.com/subpath"),
            ["https://playtests.example.com"],
        )
        self.assertEqual(default_csrf_trusted_origins("http://localhost:8000"), [])
        self.assertEqual(
            resolve_csrf_trusted_origins([], "https://playtests.example.com"),
            ["https://playtests.example.com"],
        )
        self.assertEqual(
            resolve_csrf_trusted_origins(["", "  "], "https://playtests.example.com"),
            ["https://playtests.example.com"],
        )
        self.assertEqual(
            resolve_csrf_trusted_origins(["https://custom.example.com"], "https://playtests.example.com"),
            ["https://custom.example.com"],
        )
        self.assertEqual(parse_ingestion_limits(""), {})
        self.assertEqual(parse_ingestion_limits("   "), {})
        self.assertEqual(parse_ingestion_limits(None), {})
        self.assertEqual(
            parse_ingestion_limits('{"max_project_events_per_day": 1000}'),
            {"max_project_events_per_day": 1000},
        )
        for bad_json in ("{bad", "[]", "123", '"text"'):
            with self.subTest(bad_json=bad_json), self.assertRaises(ImproperlyConfigured):
                parse_ingestion_limits(bad_json)

    def test_adapter_registries_parsing(self):
        self.assertEqual(parse_adapter_registries(""), [])
        self.assertEqual(parse_adapter_registries("   "), [])
        self.assertEqual(parse_adapter_registries(None), [])
        self.assertEqual(
            parse_adapter_registries("/srv/a/registry.json, my_studio.adapters , "),
            ["/srv/a/registry.json", "my_studio.adapters"],
        )
        self.assertEqual(
            parse_adapter_registries('["/srv/a/registry.json", "my_studio.adapters"]'),
            ["/srv/a/registry.json", "my_studio.adapters"],
        )
        self.assertEqual(parse_adapter_registries("[]"), [])
        for bad in ("[bad", "{}", '{"a": 1}', "[123]", '[""]', '["  "]'):
            with self.subTest(bad=bad), self.assertRaises(ImproperlyConfigured):
                parse_adapter_registries(bad)

    def test_empty_string_env_overrides_and_limits_in_clean_process(self):
        probe = (
            "import json, django; django.setup(); from django.conf import settings; "
            "print(json.dumps({"
            "'proxy_header': settings.SECURE_PROXY_SSL_HEADER, "
            "'csrf_origins': settings.CSRF_TRUSTED_ORIGINS, "
            "'referrer_policy': settings.SECURE_REFERRER_POLICY, "
            "'maintenance_max_age': settings.MAINTENANCE_MAX_AGE_MINUTES, "
            "'ingestion_limits': settings.PLAYTESTS_INGESTION_LIMITS, "
            "'adapter_registries': settings.PLAYTESTS_ADAPTER_REGISTRIES, "
            "'csp': settings.CONTENT_SECURITY_POLICY, "
            "}))"
        )
        with TemporaryDirectory() as folder:
            reg_path = Path(folder) / "registry.json"
            reg_path.write_text(json.dumps({"envelope_version": "1.0", "adapters": {}}))
            prod_env = _clean_env(
                DJANGO_ENV="production",
                DJANGO_SECRET_KEY=STRONG_TEST_KEY,
                DJANGO_ALLOWED_HOSTS="playtests.example.com",
                PUBLIC_BASE_URL="https://playtests.example.com",
                DJANGO_CSRF_TRUSTED_ORIGINS="",
                DJANGO_SECURE_PROXY_SSL_HEADER="",
                PLAYTESTS_COLLECTION_ENABLED="false",
                MAINTENANCE_MAX_AGE_MINUTES="",
                PLAYTESTS_INGESTION_LIMITS='{"requests_per_project_per_minute": 30}',
                PLAYTESTS_ADAPTER_REGISTRIES=f"{reg_path}, ",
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
        self.assertIsNone(data["proxy_header"])
        self.assertEqual(data["csrf_origins"], ["https://playtests.example.com"])
        self.assertEqual(data["referrer_policy"], "no-referrer")
        self.assertEqual(data["maintenance_max_age"], DEFAULT_MAINTENANCE_MAX_AGE_MINUTES)
        self.assertEqual(data["ingestion_limits"], {"requests_per_project_per_minute": 30})
        self.assertEqual(data["adapter_registries"], [str(reg_path)])
        self.assertEqual(data["csp"], CONTENT_SECURITY_POLICY)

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
            "'adapter_registries': settings.PLAYTESTS_ADAPTER_REGISTRIES, "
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
        self.assertEqual(data["adapter_registries"], [])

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
        assert spec is not None and spec.loader is not None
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

    @override_settings(PLAYTESTS_ALLOWED_ORIGINS=["https://html-classic.itch.zone", "https://play.example.com:8443"])
    def test_allowed_origins_system_check_accepts_exact_https_origins(self):
        errors = [item for item in run_checks(tags=[Tags.security]) if item.id == "playtests.E001"]
        self.assertEqual(errors, [])

    def test_allowed_origins_system_check_rejects_malformed_entries(self):
        bad_values = (
            ["https://html-classic.itch.zone/"],
            ["http://html-classic.itch.zone"],
            ["https://*.itch.zone"],
            ["https://html-classic.itch.zone/game"],
            ["https://html-classic.itch.zone?foo=bar"],
            ["https://user:pass@html-classic.itch.zone"],
            [" https://html-classic.itch.zone"],
            ["not-an-origin"],
            "https://html-classic.itch.zone",
        )
        for bad in bad_values:
            with self.subTest(bad=bad), override_settings(PLAYTESTS_ALLOWED_ORIGINS=bad):
                errors = [item for item in run_checks(tags=[Tags.security]) if item.id == "playtests.E001"]
                self.assertTrue(errors, f"Expected playtests.E001 for {bad!r}")

    def test_deploy_check_fails_on_invalid_allowed_origin_in_clean_process(self):
        prod_env = _clean_env(
            DJANGO_ENV="production",
            DJANGO_SECRET_KEY=STRONG_TEST_KEY,
            DJANGO_ALLOWED_HOSTS="playtests.example.com",
            PUBLIC_BASE_URL="https://playtests.example.com",
            PLAYTESTS_ALLOWED_ORIGINS="https://html-classic.itch.zone/",
        )
        result = subprocess.run(
            [sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"],
            cwd=REPO_ROOT,
            env=prod_env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("playtests.E001", result.stderr + result.stdout)

    def test_wsgi_startup_fails_fast_on_invalid_origins_or_ingestion_limits(self):
        base_env = _clean_env(
            DJANGO_ENV="production",
            DJANGO_SECRET_KEY=STRONG_TEST_KEY,
            DJANGO_ALLOWED_HOSTS="playtests.example.com",
            PUBLIC_BASE_URL="https://playtests.example.com",
            PLAYTESTS_ALLOWED_ORIGINS="https://html-classic.itch.zone",
            PLAYTESTS_INGESTION_LIMITS='{"requests_per_project_per_minute": 60, "requests_global_per_minute": 120}',
        )
        ok = subprocess.run(
            [sys.executable, "-c", "import config.wsgi; assert config.wsgi.application is not None"],
            cwd=REPO_ROOT,
            env=base_env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)

        cases = (
            ("bad_origin", {"PLAYTESTS_ALLOWED_ORIGINS": "https://html-classic.itch.zone/"}, "playtests.E001"),
            ("unknown_limit_key", {"PLAYTESTS_INGESTION_LIMITS": '{"unknown_key": 5}'}, "playtests.E010"),
            ("above_contract", {"PLAYTESTS_INGESTION_LIMITS": '{"max_events_per_batch": 999}'}, "playtests.E010"),
            (
                "global_not_above_project",
                {"PLAYTESTS_INGESTION_LIMITS": '{"requests_global_per_minute": 120}'},
                "playtests.E010",
            ),
            (
                "global_below_project",
                {
                    "PLAYTESTS_INGESTION_LIMITS": (
                        '{"requests_global_per_minute": 50, "requests_per_project_per_minute": 60}'
                    )
                },
                "playtests.E010",
            ),
        )
        for label, overrides, expected_id in cases:
            with self.subTest(case=label):
                env = {**base_env, **overrides}
                result = subprocess.run(
                    [sys.executable, "-c", "import config.wsgi"],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                combined = result.stderr + result.stdout
                self.assertIn("ImproperlyConfigured", combined)
                self.assertIn(expected_id, combined)

        bad_registry = subprocess.run(
            [sys.executable, "-c", "import config.wsgi"],
            cwd=REPO_ROOT,
            env={**base_env, "PLAYTESTS_ADAPTER_REGISTRIES": '["nonexistent.registry.module"]'},
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(bad_registry.returncode, 0)

    def test_validate_startup_config_helper_enforces_origins_and_policy(self):
        from apps.playtests.checks import validate_startup_config

        with override_settings(
            PLAYTESTS_ALLOWED_ORIGINS=["https://html-classic.itch.zone"],
            PLAYTESTS_INGESTION_LIMITS={"requests_per_project_per_minute": 60, "requests_global_per_minute": 120},
        ):
            validate_startup_config()
        with (
            override_settings(PLAYTESTS_ALLOWED_ORIGINS=["http://insecure.example.com"]),
            self.assertRaisesRegex(ImproperlyConfigured, "playtests.E001"),
        ):
            validate_startup_config()
        with (
            override_settings(
                PLAYTESTS_ALLOWED_ORIGINS=[],
                PLAYTESTS_INGESTION_LIMITS={"requests_global_per_minute": 120, "requests_per_project_per_minute": 120},
            ),
            self.assertRaisesRegex(ImproperlyConfigured, "playtests.E010"),
        ):
            validate_startup_config()
        with (
            override_settings(
                PLAYTESTS_ALLOWED_ORIGINS=[],
                PLAYTESTS_INGESTION_LIMITS={},
                PLAYTESTS_ADAPTER_REGISTRIES=["nonexistent.registry.module"],
            ),
            self.assertRaisesRegex(ImproperlyConfigured, "playtests.E011"),
        ):
            validate_startup_config()

    def test_env_example_and_compose_quickstart_fail_closed_on_debug(self):
        env_example = (REPO_ROOT / ".env.example").read_text()
        self.assertIn("\nDJANGO_DEBUG=false\n", env_example)
        self.assertNotIn("\nDJANGO_DEBUG=true\n", env_example)
        self.assertNotIn("\nDJANGO_ENV=development\n", env_example)
        self.assertIn("PLAYTESTS_ADAPTER_REGISTRIES", env_example)
        compose_yml = (REPO_ROOT / "docker-compose.yml").read_text()
        self.assertIn("exit 1", compose_yml)
        self.assertIn("trap 'exit 0' TERM INT", compose_yml)
        self.assertIn("PLAYTESTS_ADAPTER_REGISTRIES:", compose_yml)
        self.assertIn("GUNICORN_GRACEFUL_TIMEOUT:", compose_yml)
        self.assertIn("GUNICORN_KEEPALIVE:", compose_yml)
        self.assertIn("DJANGO_CONN_MAX_AGE:", compose_yml)
        self.assertIn("disable: true", compose_yml)
        self.assertIn('"playtest_status", "--check"', compose_yml)
        dockerfile = (REPO_ROOT / "Dockerfile").read_text()
        self.assertNotIn("HEALTHCHECK", dockerfile)
        dockerignore = (REPO_ROOT / ".dockerignore").read_text()
        self.assertIn(".mypy_cache", dockerignore)
        deploy_readme = (REPO_ROOT / "deploy" / "README.md").read_text()
        self.assertIn("exit 1", deploy_readme)
        self.assertIn("--after", deploy_readme)
        self.assertNotIn("until python manage.py purge_playtests", deploy_readme)
        self.assertIn("reconcile_playtest_budget", deploy_readme)
        self.assertIn("playtest_erasures export", deploy_readme)
        self.assertIn("playtest_erasures apply", deploy_readme)

    def test_strict_content_security_policy_header_on_responses(self):
        for path, expected_status in (
            (reverse("login"), 200),
            (reverse("healthz"), 200),
            (reverse("playtests:index"), 302),
            ("/accounts/password_reset/", 404),
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, expected_status)
                csp = response["Content-Security-Policy"]
                self.assertEqual(csp, CONTENT_SECURITY_POLICY)
                self.assertIn("default-src 'self'", csp)
                self.assertIn("frame-ancestors 'none'", csp)
                self.assertIn("form-action 'self'", csp)
                self.assertNotIn("unsafe-inline", csp)
                self.assertNotIn("unsafe-eval", csp)

    def test_unconfigured_password_reset_routes_are_not_exposed(self):
        for name in ("login", "logout", "password_change", "password_change_done"):
            self.assertTrue(reverse(name).startswith("/accounts/"))
        login_response = self.client.get(reverse("login"))
        self.assertEqual(login_response.status_code, 200)
        self.assertEqual(login_response["Referrer-Policy"], "no-referrer")
        for path in ("/accounts/password_reset/", "/accounts/password_reset/done/", "/accounts/reset/done/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_nginx_sample_enforces_privacy_safe_logging_csp_edge_sizing_and_error_cors(self):
        nginx_conf = (REPO_ROOT / "deploy" / "nginx.conf").read_text()
        self.assertIn("zone=playtest_ingest:10m rate=2r/s;", nginx_conf)
        self.assertIn("limit_req zone=playtest_ingest burst=16 nodelay;", nginx_conf)
        self.assertIn("map $http_origin $playtest_cors_origin", nginx_conf)
        self.assertNotIn('Access-Control-Allow-Origin "*"', nginx_conf)
        self.assertIn("proxy_intercept_errors off;", nginx_conf)
        for code in (413, 429, 502, 503, 504):
            self.assertIn(f"error_page {code} = @playtest_ingest_{code};", nginx_conf)
            self.assertIn(f"location @playtest_ingest_{code}", nginx_conf)
        self.assertIn("add_header Access-Control-Allow-Origin $playtest_cors_origin always;", nginx_conf)
        self.assertIn("add_header Access-Control-Expose-Headers $playtest_cors_expose_headers always;", nginx_conf)
        self.assertIn('add_header Vary "Origin" always;', nginx_conf)
        self.assertIn("proxy_hide_header Content-Security-Policy;", nginx_conf)
        self.assertIn(f'add_header Content-Security-Policy "{CONTENT_SECURITY_POLICY}" always;', nginx_conf)
        self.assertIn("map $uri $playtest_loggable", nginx_conf)
        self.assertIn("~^/playtests/", nginx_conf)
        self.assertIn("~^/api/playtests/", nginx_conf)
        self.assertIn("~^/admin/playtests/", nginx_conf)
        self.assertIn("location /admin/playtests/", nginx_conf)
        self.assertIn("log_format playtest_safe", nginx_conf)
        log_format_section = nginx_conf.split("log_format playtest_safe", 1)[1].split(";", 1)[0]
        self.assertNotIn("$http_referer", log_format_section)
        self.assertNotIn("$request_uri", log_format_section)
        self.assertNotIn("$args", log_format_section)
        self.assertIn("playtest_safe if=$playtest_loggable;", nginx_conf)
        self.assertIn("log_not_found off;", nginx_conf)
        self.assertIn('add_header Referrer-Policy "no-referrer" always;', nginx_conf)
        self.assertIn("error_log /var/log/nginx/playtest-lab.error.log crit;", nginx_conf)


def _resolved_imports(path: Path) -> set[str]:
    """Return dotted module names imported by a Python file under REPO_ROOT."""
    rel = path.relative_to(REPO_ROOT).with_suffix("")
    parts = list(rel.parts)
    package_parts = parts[:-1] if parts[-1] == "__init__" else parts[:-1]
    tree = ast.parse(path.read_text(), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
            else:
                up = len(package_parts) - (node.level - 1)
                prefix = package_parts[: max(0, up)]
                base = ".".join([*prefix, *([node.module] if node.module else [])])
            if base:
                found.add(base)
            for alias in node.names:
                if alias.name != "*" and base:
                    found.add(f"{base}.{alias.name}")
    return found


class ImportLayeringContractTests(SimpleTestCase):
    """AST-enforced architectural import boundaries."""

    def _assert_no_forbidden(self, paths, forbidden_prefixes):
        for path in paths:
            if "migrations" in path.parts:
                continue
            imports = _resolved_imports(path)
            for target in sorted(imports):
                for prefix in forbidden_prefixes:
                    if target == prefix or target.startswith(prefix + "."):
                        self.fail(f"Layering violation: {path.relative_to(REPO_ROOT)} imports {target}")

    def test_core_never_imports_playtests_or_registry(self):
        self._assert_no_forbidden(
            sorted((REPO_ROOT / "apps" / "core").rglob("*.py")),
            ("apps.playtests", "apps.registry", "apps.alumni"),
        )

    def test_contract_and_errors_stay_django_free(self):
        self._assert_no_forbidden(
            [
                REPO_ROOT / "apps" / "playtests" / "contract.py",
                REPO_ROOT / "apps" / "playtests" / "contract_limits.py",
                REPO_ROOT / "apps" / "playtests" / "adapter_api.py",
                REPO_ROOT / "apps" / "playtests" / "errors.py",
            ],
            (
                "django",
                "apps.playtests.models",
                "apps.playtests.views",
                "apps.playtests.review",
                "apps.playtests.receiver",
                "apps.playtests.ingestion",
                "apps.playtests.operations",
                "apps.playtests.retention",
                "apps.playtests.policy",
                "apps.playtests.checks",
                "apps.playtests.health",
            ),
        )

    def test_adapters_never_import_django_http_views_or_orm(self):
        self._assert_no_forbidden(
            sorted((REPO_ROOT / "apps" / "playtests" / "adapters").rglob("*.py"))
            + sorted((REPO_ROOT / "adapters_builtin").rglob("*.py")),
            (
                "django.http",
                "django.views",
                "django.shortcuts",
                "django.urls",
                "django.forms",
                "django.contrib",
                "django.db",
                "django.core.handlers",
                "apps.playtests.models",
                "apps.playtests.views",
                "apps.playtests.review",
                "apps.playtests.receiver",
                "apps.playtests.ingestion",
                "apps.playtests.operations",
                "apps.playtests.retention",
                "apps.playtests.policy",
                "apps.playtests.checks",
                "apps.playtests.health",
                "apps.playtests.forms",
                "apps.playtests.admin",
                "apps.playtests.permissions",
                "apps.playtests.privacy",
                "apps.playtests.rates",
                "apps.playtests.summaries",
                "apps.playtests.urls",
                "apps.playtests.api_urls",
            ),
        )

    def test_reporting_stays_pure_dispatch_and_registry_models_decoupled(self):
        self._assert_no_forbidden(
            [REPO_ROOT / "apps" / "playtests" / "reporting.py"],
            (
                "django",
                "adapters_builtin.awakening",
                "adapters_builtin.awakening3",
                "adapters_builtin.awakening4",
                "adapters_builtin.awakening5",
                "adapters_builtin.awakening6",
                "adapters_builtin.awakening_reporting",
                "adapters_builtin.laneheroes",
                "apps.playtests.adapters.starter",
            ),
        )
        self._assert_no_forbidden(
            [REPO_ROOT / "apps" / "registry" / "models.py"],
            ("apps.playtests",),
        )
        self._assert_no_forbidden(
            [REPO_ROOT / "apps" / "playtests" / "retention.py"],
            ("apps.playtests.ingestion", "apps.playtests.receiver", "apps.playtests.views", "apps.playtests.review"),
        )

    def test_replay_and_summary_layers_never_import_http_entry_points(self):
        self._assert_no_forbidden(
            [REPO_ROOT / "apps" / "playtests" / f"{name}.py" for name in ("replay", "summaries", "importer")],
            (
                "apps.playtests.receiver",
                "apps.playtests.views",
                "apps.playtests.privacy",
                "apps.playtests.urls",
                "apps.playtests.api_urls",
                "django.urls",
                "django.http",
                "django.views",
                "django.shortcuts",
                "django.core.handlers",
            ),
        )
        self._assert_no_forbidden(
            [REPO_ROOT / "apps" / "playtests" / "review.py"],
            ("apps.playtests.views",),
        )
        self._assert_no_forbidden(
            [REPO_ROOT / "apps" / "playtests" / "checks.py"],
            ("apps.playtests.receiver",),
        )

    def test_core_template_libraries_are_game_independent(self):
        directory = REPO_ROOT / "apps" / "playtests" / "templatetags"
        self.assertEqual(
            {path.name for path in directory.glob("*.py")}, {"__init__.py", "adapter_tags.py", "playtest_tags.py"}
        )


class MaintenanceLoopTests(SimpleTestCase):
    @staticmethod
    def _compose_maintenance_script():
        compose = (REPO_ROOT / "docker-compose.yml").read_text()
        command = compose.split("        set -u\n", 1)[1].split("\nvolumes:", 1)[0]
        script = "set -u\n" + "\n".join(line[8:] for line in command.splitlines())
        return script.replace("$$", "$").replace("while true; do", "for cycle in 1; do")

    def test_summary_rebuild_carries_next_after_and_stops_on_null_or_pass_limit(self):
        script = self._compose_maintenance_script()
        cases = (
            # (next_after sequence, complete sequence, max_passes, expected --after args)
            ([100, None], [False, False], 5, ["0", "100"]),
            ([100, 200, 300], [False, False, False], 2, ["0", "100"]),
            ([0, None], [False, True], 5, ["0", "0"]),
        )
        for cursors, completes, maximum, expected_afters in cases:
            with self.subTest(cursors=cursors, maximum=maximum), TemporaryDirectory() as folder:
                root = Path(folder)
                runner = root / "python"
                runner.write_text(
                    f"#!{sys.executable}\n"
                    "import json, os, pathlib, sys\n"
                    "if sys.argv[1] == '-c': os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"
                    "log = pathlib.Path(os.environ['MAINTENANCE_TEST_LOG'])\n"
                    "entries = json.loads(log.read_text()) if log.exists() else []\n"
                    "name = sys.argv[2]\n"
                    "after = sys.argv[sys.argv.index('--after') + 1] if '--after' in sys.argv else None\n"
                    "idx = sum(1 for item in entries if item['name'] == name)\n"
                    "entries.append({'name': name, 'after': after})\n"
                    "log.write_text(json.dumps(entries))\n"
                    "if name == 'rebuild_playtest_summaries':\n"
                    "    cursors = json.loads(os.environ['CURSORS'])\n"
                    "    completes = json.loads(os.environ['COMPLETES'])\n"
                    "    print(json.dumps({'next_after': cursors[idx], 'complete': completes[idx]}))\n"
                    "else:\n"
                    "    print(json.dumps({'complete': True}))\n"
                )
                runner.chmod(0o755)
                sleeper = root / "sleep"
                sleeper.write_text("#!/bin/sh\nexit 0\n")
                sleeper.chmod(0o755)
                log = root / "calls.json"
                result = subprocess.run(
                    ["sh", "-c", script],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    env={
                        **os.environ,
                        "PATH": f"{root}:{os.environ['PATH']}",
                        "MAINTENANCE_TEST_LOG": str(log),
                        "CURSORS": json.dumps(cursors),
                        "COMPLETES": json.dumps(completes),
                        "SUMMARY_MAX_PASSES": str(maximum),
                    },
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                entries = json.loads(log.read_text())
                self.assertEqual(
                    [item["name"] for item in entries],
                    ["purge_playtests", *["rebuild_playtest_summaries"] * len(expected_afters), "playtest_status"],
                )
                self.assertEqual(
                    [item["after"] for item in entries if item["name"] == "rebuild_playtest_summaries"],
                    expected_afters,
                )

    def test_maintenance_loop_treats_exit_3_as_progressing_and_logs_real_failures(self):
        script = self._compose_maintenance_script()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            runner = root / "python"
            log = root / "purge_calls.txt"
            runner.write_text(
                f"#!{sys.executable}\n"
                "import os, pathlib, sys\n"
                "if sys.argv[1] == '-c': os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"
                "cmd = sys.argv[2]\n"
                "if cmd == 'purge_playtests':\n"
                "    log = pathlib.Path(os.environ['PURGE_LOG'])\n"
                "    n = int(log.read_text()) + 1 if log.exists() else 1\n"
                "    log.write_text(str(n))\n"
                "    sys.exit(3 if n < 3 else 0)\n"
                'print(\'{"next_after": null, "complete": true}\')\n'
            )
            runner.chmod(0o755)
            sleeper = root / "sleep"
            sleeper.write_text("#!/bin/sh\nexit 0\n")
            sleeper.chmod(0o755)
            ok = subprocess.run(
                ["sh", "-c", script],
                capture_output=True,
                text=True,
                timeout=10,
                env={
                    **os.environ,
                    "PATH": f"{root}:{os.environ['PATH']}",
                    "PURGE_LOG": str(log),
                    "PURGE_MAX_PASSES": "5",
                    "SUMMARY_MAX_PASSES": "1",
                },
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(log.read_text(), "3")
            self.assertNotIn("purge_playtests failed", ok.stderr)

            runner.write_text(
                f"#!{sys.executable}\n"
                "import os, sys\n"
                "if sys.argv[1] == '-c': os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"
                "codes = {'purge_playtests': 1, 'rebuild_playtest_summaries': 4, 'playtest_status': 5}\n"
                "sys.exit(codes[sys.argv[2]])\n"
            )
            runner.chmod(0o755)
            result = subprocess.run(
                ["sh", "-c", script],
                capture_output=True,
                text=True,
                timeout=10,
                env={
                    **os.environ,
                    "PATH": f"{root}:{os.environ['PATH']}",
                    "PURGE_MAX_PASSES": "1",
                    "SUMMARY_MAX_PASSES": "1",
                },
            )
            self.assertEqual(result.returncode, 0)
            self.assertIn("purge_playtests failed (exit=1", result.stderr)
            self.assertIn("rebuild_playtest_summaries failed (exit=4", result.stderr)
            self.assertIn("playtest_status --check failed (exit=5)", result.stderr)

    def test_cron_purge_and_rebuild_snippets_handle_exit_codes_and_cursors(self):
        deploy_readme = (REPO_ROOT / "deploy" / "README.md").read_text()
        cron_block = deploy_readme.split("```cron\n", 1)[1].split("\n```", 1)[0]
        cron_lines = [line.strip() for line in cron_block.splitlines() if line.strip()]
        self.assertEqual(len(cron_lines), 2)
        for line in cron_lines:
            self.assertNotIn("%", line, "Raw '%' in crontab lines breaks cron execution.")
        purge_cmd = cron_lines[0].split("cd /srv/playtest-lab && ", 1)[1]
        rebuild_cmd = cron_lines[1].split("cd /srv/playtest-lab && ", 1)[1]

        with TemporaryDirectory() as folder:
            root = Path(folder)
            venv_bin = root / ".venv" / "bin"
            venv_bin.mkdir(parents=True)
            runner = venv_bin / "python"
            # Test cron purge loop: exit 3 continues silently until 0, exit 1 alerts and exits 1.
            runner.write_text(
                f"#!{sys.executable}\n"
                "import os, pathlib, sys\n"
                "if sys.argv[2] == 'playtest_status': sys.exit(0)\n"
                "if os.environ.get('FORCE_EXIT'): sys.exit(int(os.environ['FORCE_EXIT']))\n"
                "log = pathlib.Path(os.environ['PURGE_LOG'])\n"
                "n = int(log.read_text()) + 1 if log.exists() else 1\n"
                "log.write_text(str(n))\n"
                "sys.exit(3 if n < 3 else 0)\n"
            )
            runner.chmod(0o755)
            purge_log = root / "purge_count.txt"
            purge_ok = subprocess.run(
                ["sh", "-c", purge_cmd],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
                env={**os.environ, "PURGE_LOG": str(purge_log)},
            )
            self.assertEqual(purge_ok.returncode, 0, purge_ok.stderr)
            self.assertEqual(purge_log.read_text(), "3")
            self.assertNotIn("purge_playtests failed", purge_ok.stderr)

            purge_fail = subprocess.run(
                ["sh", "-c", purge_cmd],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
                env={**os.environ, "FORCE_EXIT": "1"},
            )
            self.assertEqual(purge_fail.returncode, 1)
            self.assertIn("purge_playtests failed (exit=1", purge_fail.stderr)

            runner.write_text(
                f"#!{sys.executable}\n"
                "import json, os, pathlib, sys\n"
                "if sys.argv[1] == '-c': os.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n"
                "if os.environ.get('FORCE_EXIT'):\n"
                "    sys.exit(int(os.environ['FORCE_EXIT']))\n"
                "log = pathlib.Path(os.environ['CRON_TEST_LOG'])\n"
                "seen = json.loads(log.read_text()) if log.exists() else []\n"
                "after = sys.argv[sys.argv.index('--after') + 1]\n"
                "cursors = json.loads(os.environ['CURSORS'])\n"
                "idx = len(seen)\n"
                "seen.append(after)\n"
                "log.write_text(json.dumps(seen))\n"
                "print(json.dumps({'next_after': cursors[idx], 'complete': False}))\n"
            )
            runner.chmod(0o755)
            log = root / "seen.json"
            ok = subprocess.run(
                ["sh", "-c", rebuild_cmd],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
                env={**os.environ, "CRON_TEST_LOG": str(log), "CURSORS": json.dumps([100, 200, None])},
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)
            self.assertEqual(json.loads(log.read_text()), ["0", "100", "200"])

            failed = subprocess.run(
                ["sh", "-c", rebuild_cmd],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=10,
                env={**os.environ, "FORCE_EXIT": "7"},
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("rebuild_playtest_summaries failed (exit=7", failed.stderr)


@unittest.skipUnless(connection.vendor == "postgresql", "PostgreSQL lock_timeout test requires PostgreSQL")
@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class PostgresWebTimeoutTests(TransactionTestCase):
    """Web lock_timeout maps PostgreSQL LockNotAvailable to 503 Retry-After without hanging."""

    def test_lock_timeout_returns_503_with_retry_after(self):
        import psycopg

        from apps.playtests.models import PlaytestProject, PlaytestRound
        from apps.playtests.test_ingestion import FIXTURES
        from apps.playtests.tests import create_build
        from apps.registry.models import Project, Studio

        studio = Studio.objects.create(name="Timeout Studio", slug="timeout-studio")
        project = Project.objects.create(studio=studio, title="Timeout Game", slug="timeout-game")
        lab = PlaytestProject.objects.create(project=project, is_enabled=True)
        build = create_build(project=lab, label="B1", source_revision="r1")
        now = timezone.now()
        round_ = PlaytestRound.objects.create(
            build=build,
            label="R1",
            question="Timeout?",
            opened_at=now - timedelta(days=1),
            closes_at=now + timedelta(days=5),
            collection_paused=False,
        )
        body = json.loads((FIXTURES / "new-run.json").read_text())
        body.update(collection_id=str(round_.collection_id), round_id=str(round_.pk), build_id=str(build.pk))

        params = connection.get_connection_params()
        blocker = psycopg.connect(**params)
        try:
            blocker.autocommit = False
            with blocker.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM playtests_playtestproject WHERE id = %s FOR UPDATE",
                    [str(lab.pk)],
                )
            with connection.cursor() as cur:
                cur.execute("SET lock_timeout = '150ms'")
            started = monotonic()
            try:
                response = self.client.post(
                    "/api/playtests/v1/batches/",
                    json.dumps(body),
                    content_type="application/json",
                )
            finally:
                with connection.cursor() as cur:
                    cur.execute("SET lock_timeout = '0'")
            elapsed = monotonic() - started
        finally:
            blocker.rollback()
            blocker.close()

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"error": "storage_unavailable"})
        self.assertIn("Retry-After", response)
        self.assertLess(elapsed, 2.0)
