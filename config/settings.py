"""Standalone settings for Playtest Lab."""

import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.validators import validate_email
import environ

from apps.playtests.origins import valid_origin
from playtest_lab.label import validate_contact
from playtest_lab.text import CONTROL

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MAINTENANCE_MAX_AGE_MINUTES = 1500
DEFAULT_DB_CONN_MAX_AGE = 60
DEFAULT_DB_LOCK_TIMEOUT_MS = 2000
DEFAULT_DB_STATEMENT_TIMEOUT_MS = 10000
_DEV_SECRET_MARKERS = ("insecure", "change-me", "changeme", "replace-with")


def _is_truthy(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def should_read_dotenv(environ_map=None):
    """Read BASE_DIR/.env only in explicit development mode, never in production."""
    source = os.environ if environ_map is None else environ_map
    django_env = source.get("DJANGO_ENV", "").strip().lower()
    if django_env == "production":
        return False
    return django_env == "development" or (django_env == "" and _is_truthy(source.get("DJANGO_DEBUG", "")))


def resolve_secret_key(raw_key, *, debug, testing=False):
    cleaned = (raw_key or "").strip()
    if debug:
        return cleaned or "django-insecure-playtest-lab-dev-only"
    if testing and not cleaned:
        return "django-insecure-playtest-lab-test-only-key-not-for-production"
    if not cleaned:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is False.")
    lowered = cleaned.lower()
    if lowered.startswith("dev-") or any(marker in lowered for marker in _DEV_SECRET_MARKERS):
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY looks like a development placeholder; generate a random secret key."
        )
    if len(cleaned) < 32 or len(set(cleaned)) < 5:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be at least 32 characters with sufficient entropy.")
    return cleaned


def parse_proxy_ssl_header(raw_value):
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return None
    parts = [part.strip() for part in cleaned.split(",", 1)]
    if len(parts) != 2 or not all(parts):
        raise ImproperlyConfigured(
            "DJANGO_SECURE_PROXY_SSL_HEADER must be formatted as 'HEADER_NAME,value' "
            "(for example 'HTTP_X_FORWARDED_PROTO,https')."
        )
    return (parts[0], parts[1])


def parse_non_negative_int(raw_value, *, name, default):
    if isinstance(raw_value, bool):
        raise ImproperlyConfigured(f"{name} must be a non-negative integer.")
    cleaned = "" if raw_value is None else str(raw_value).strip()
    if not cleaned:
        return default
    try:
        value = int(cleaned)
    except ValueError as exc:
        raise ImproperlyConfigured(f"{name} must be a non-negative integer.") from exc
    if value < 0:
        raise ImproperlyConfigured(f"{name} must be a non-negative integer (>= 0).")
    return value


def resolve_maintenance_max_age(raw_value):
    return parse_non_negative_int(
        raw_value,
        name="MAINTENANCE_MAX_AGE_MINUTES",
        default=DEFAULT_MAINTENANCE_MAX_AGE_MINUTES,
    )


def configure_database(db_config, *, conn_max_age, lock_timeout_ms, statement_timeout_ms):
    configured = dict(db_config)
    if "postgresql" in configured.get("ENGINE", ""):
        configured["CONN_MAX_AGE"] = conn_max_age
        configured["CONN_HEALTH_CHECKS"] = True
        timeout_flags = []
        if lock_timeout_ms > 0:
            timeout_flags.append(f"-c lock_timeout={lock_timeout_ms}")
        if statement_timeout_ms > 0:
            timeout_flags.append(f"-c statement_timeout={statement_timeout_ms}")
        if timeout_flags:
            options = dict(configured.get("OPTIONS") or {})
            existing = str(options.get("options", "")).strip()
            options["options"] = " ".join([part for part in (existing, *timeout_flags) if part])
            configured["OPTIONS"] = options
    return configured


def default_csrf_trusted_origins(public_base_url_value):
    parsed = urlsplit(public_base_url_value)
    if parsed.scheme == "https" and parsed.netloc:
        return [f"{parsed.scheme}://{parsed.netloc}"]
    return []


def resolve_allowed_hosts(raw_hosts, public_base_url_value, *, debug=False, testing=False):
    cleaned = [str(host).strip() for host in (raw_hosts or []) if str(host).strip()]
    if cleaned:
        return cleaned
    defaults = ["localhost", "127.0.0.1", "testserver"] if (debug or testing) else []
    hostname = urlsplit(public_base_url_value or "").hostname
    if hostname and hostname not in defaults:
        return [*defaults, hostname]
    return defaults


def discrete_postgres_config(environ_map=None):
    source = os.environ if environ_map is None else environ_map
    host = (source.get("PGHOST") or source.get("POSTGRES_HOST") or "").strip()
    name = (source.get("PGDATABASE") or source.get("POSTGRES_DB") or "").strip()
    user = (source.get("PGUSER") or source.get("POSTGRES_USER") or "").strip()
    if not (host and name and user):
        return None
    password = source.get("PGPASSWORD") or source.get("POSTGRES_PASSWORD") or ""
    port = (source.get("PGPORT") or source.get("POSTGRES_PORT") or "5432").strip()
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": name,
        "USER": user,
        "PASSWORD": password,
        "HOST": host,
        "PORT": port,
    }


def sqlite_database_config(name):
    config = {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": name,
    }
    if str(name) != ":memory:":
        config["OPTIONS"] = {
            "timeout": 20,
            "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=20000;",
        }
    return config


_CACHE_BACKEND_ALIASES = {
    "locmem": "django.core.cache.backends.locmem.LocMemCache",
    "filebased": "django.core.cache.backends.filebased.FileBasedCache",
    "db": "django.core.cache.backends.db.DatabaseCache",
    "redis": "django.core.cache.backends.redis.RedisCache",
}


def resolve_caches(backend="", location="", *, cache_url=""):
    raw_backend = (backend or "").strip()
    raw_location = (location or "").strip()
    raw_url = (cache_url or "").strip()
    if not raw_backend and raw_url:
        scheme = urlsplit(raw_url).scheme.lower()
        if scheme in ("redis", "rediss"):
            return {"default": {"BACKEND": _CACHE_BACKEND_ALIASES["redis"], "LOCATION": raw_url}}
        raise ImproperlyConfigured(
            "CACHE_URL/REDIS_URL must use redis:// or rediss://, or set DJANGO_CACHE_BACKEND and DJANGO_CACHE_LOCATION."
        )
    if not raw_backend:
        return {"default": {"BACKEND": _CACHE_BACKEND_ALIASES["locmem"]}}
    resolved_backend = _CACHE_BACKEND_ALIASES.get(raw_backend.lower(), raw_backend)
    config = {"BACKEND": resolved_backend}
    if raw_location:
        config["LOCATION"] = raw_location
    elif resolved_backend != _CACHE_BACKEND_ALIASES["locmem"]:
        raise ImproperlyConfigured(f"DJANGO_CACHE_LOCATION must be set when DJANGO_CACHE_BACKEND is {raw_backend!r}.")
    return {"default": config}


def resolve_csrf_trusted_origins(raw_origins, public_base_url_value):
    cleaned = [str(origin).strip() for origin in (raw_origins or []) if str(origin).strip()]
    return cleaned or default_csrf_trusted_origins(public_base_url_value)


def parse_ingestion_limits(raw_value):
    cleaned = "" if raw_value is None else str(raw_value).strip()
    if not cleaned:
        return {}
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ImproperlyConfigured("PLAYTESTS_INGESTION_LIMITS must be valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise ImproperlyConfigured("PLAYTESTS_INGESTION_LIMITS must be a JSON object.")
    return parsed


def parse_adapter_registries(raw_value):
    cleaned = "" if raw_value is None else str(raw_value).strip()
    if not cleaned:
        return []
    if cleaned.startswith(("[", "{")):
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise ImproperlyConfigured(
                "PLAYTESTS_ADAPTER_REGISTRIES must be a JSON list or comma-separated list."
            ) from exc
        if not isinstance(parsed, list):
            raise ImproperlyConfigured("PLAYTESTS_ADAPTER_REGISTRIES JSON value must be a list of paths or modules.")
        items = []
        for entry in parsed:
            if not isinstance(entry, str) or not entry.strip():
                raise ImproperlyConfigured("PLAYTESTS_ADAPTER_REGISTRIES entries must be non-empty strings.")
            items.append(entry.strip())
        return items
    return [part.strip() for part in cleaned.split(",") if part.strip()]


_IS_TEST_COMMAND = len(sys.argv) > 1 and Path(sys.argv[0]).name == "manage.py" and sys.argv[1] == "test"
_IS_SCHEMA_COMMAND = (
    len(sys.argv) > 1 and Path(sys.argv[0]).name == "manage.py" and sys.argv[1] in ("migrate", "makemigrations")
)

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
    PLAYTESTS_COLLECTION_ENABLED=(bool, False),
    PLAYTESTS_ALLOWED_ORIGINS=(list, []),
)

env_file = BASE_DIR / ".env"
if should_read_dotenv() and env_file.exists():
    environ.Env.read_env(env_file)

DEBUG = env.bool("DJANGO_DEBUG", default=False)
SECRET_KEY = resolve_secret_key(env.str("DJANGO_SECRET_KEY", default=""), debug=DEBUG, testing=_IS_TEST_COMMAND)
PUBLIC_BASE_URL = env.str(
    "PUBLIC_BASE_URL",
    default="http://localhost:8000" if (DEBUG or _IS_TEST_COMMAND) else "",
).rstrip("/")
ALLOWED_HOSTS = resolve_allowed_hosts(
    env.list("DJANGO_ALLOWED_HOSTS", default=[]),
    PUBLIC_BASE_URL,
    debug=DEBUG,
    testing=_IS_TEST_COMMAND,
)

PLAYTESTS_ADAPTER_REGISTRIES = parse_adapter_registries(env.str("PLAYTESTS_ADAPTER_REGISTRIES", default=""))
# Resolve trusted resources before app population. Invalid declarations are reported
# as E011 by manage.py check and refused by WSGI startup.
from apps.playtests.adapters import registry_apps  # noqa: E402

_ADAPTER_ASSET_ERROR = None
try:
    _ADAPTER_APPS = registry_apps(PLAYTESTS_ADAPTER_REGISTRIES)
except Exception as exc:
    _ADAPTER_ASSET_ERROR = str(exc)
    _ADAPTER_APPS = registry_apps([])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "apps.core",
    "apps.alumni",
    "apps.registry",
    "apps.playtests",
    *[declaration for declaration, _locale in _ADAPTER_APPS.values()],
]

MIDDLEWARE = [
    "apps.core.middleware.HealthCheckMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "apps.core.middleware.ContentSecurityPolicyMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.i18n",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "config.settings.public_base_url",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

_DB_DEFAULT_CONN_MAX_AGE = 0 if (_IS_TEST_COMMAND or _IS_SCHEMA_COMMAND) else DEFAULT_DB_CONN_MAX_AGE
_DB_DEFAULT_LOCK_TIMEOUT_MS = 0 if (_IS_TEST_COMMAND or _IS_SCHEMA_COMMAND) else DEFAULT_DB_LOCK_TIMEOUT_MS
_DB_DEFAULT_STATEMENT_TIMEOUT_MS = 0 if (_IS_TEST_COMMAND or _IS_SCHEMA_COMMAND) else DEFAULT_DB_STATEMENT_TIMEOUT_MS
DB_CONN_MAX_AGE = parse_non_negative_int(
    env.str("DJANGO_CONN_MAX_AGE", default=""),
    name="DJANGO_CONN_MAX_AGE",
    default=_DB_DEFAULT_CONN_MAX_AGE,
)
DB_LOCK_TIMEOUT_MS = parse_non_negative_int(
    env.str("DJANGO_DB_LOCK_TIMEOUT_MS", default=""),
    name="DJANGO_DB_LOCK_TIMEOUT_MS",
    default=_DB_DEFAULT_LOCK_TIMEOUT_MS,
)
DB_STATEMENT_TIMEOUT_MS = parse_non_negative_int(
    env.str("DJANGO_DB_STATEMENT_TIMEOUT_MS", default=""),
    name="DJANGO_DB_STATEMENT_TIMEOUT_MS",
    default=_DB_DEFAULT_STATEMENT_TIMEOUT_MS,
)

_ALLOW_SQLITE = env.bool("DJANGO_ALLOW_SQLITE", default=False)
if env("DATABASE_URL", default=""):
    DATABASES = {
        "default": configure_database(
            env.db("DATABASE_URL"),
            conn_max_age=DB_CONN_MAX_AGE,
            lock_timeout_ms=DB_LOCK_TIMEOUT_MS,
            statement_timeout_ms=DB_STATEMENT_TIMEOUT_MS,
        )
    }
elif (_pg_config := discrete_postgres_config()) is not None:
    DATABASES = {
        "default": configure_database(
            _pg_config,
            conn_max_age=DB_CONN_MAX_AGE,
            lock_timeout_ms=DB_LOCK_TIMEOUT_MS,
            statement_timeout_ms=DB_STATEMENT_TIMEOUT_MS,
        )
    }
elif DEBUG or _IS_TEST_COMMAND or _IS_SCHEMA_COMMAND or _ALLOW_SQLITE:
    DATABASES = {
        "default": sqlite_database_config(BASE_DIR / "db.sqlite3"),
    }
else:
    raise ImproperlyConfigured(
        "DATABASE_URL (or PGHOST/POSTGRES_HOST) must be set when DJANGO_DEBUG is False. "
        "Set DJANGO_ALLOW_SQLITE=true only for local checks or single-instance smoke tests."
    )

CACHES = resolve_caches(
    env.str("DJANGO_CACHE_BACKEND", default=""),
    env.str("DJANGO_CACHE_LOCATION", default=""),
    cache_url=env.str("CACHE_URL", default="") or env.str("REDIS_URL", default=""),
)

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en"
LANGUAGES = [
    ("en", "English"),
    ("es", "Español"),
]
LOCALE_PATHS = [BASE_DIR / "locale", *[locale for _app, locale in _ADAPTER_APPS.values() if locale.is_dir()]]
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if (DEBUG or _IS_TEST_COMMAND)
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        ),
    },
}
WHITENOISE_USE_FINDERS = DEBUG or _IS_TEST_COMMAND

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/playtests/"
LOGOUT_REDIRECT_URL = "/accounts/login/"

# Security defaults: hardened whenever DEBUG is False (outside manage.py test).
_HARDENED = not DEBUG and not _IS_TEST_COMMAND
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=_HARDENED)
SECURE_REDIRECT_EXEMPT = [r"^healthz/$", r"^readyz/$"]
SESSION_COOKIE_SECURE = env.bool("DJANGO_SESSION_COOKIE_SECURE", default=_HARDENED)
CSRF_COOKIE_SECURE = env.bool("DJANGO_CSRF_COOKIE_SECURE", default=_HARDENED)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "no-referrer"
X_FRAME_OPTIONS = "DENY"
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'"
)
SECURE_HSTS_SECONDS = env.int("DJANGO_SECURE_HSTS_SECONDS", default=31536000 if _HARDENED else 0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool(
    "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS",
    default=False,
)
SECURE_HSTS_PRELOAD = env.bool(
    "DJANGO_SECURE_HSTS_PRELOAD",
    default=False,
)
SECURE_PROXY_SSL_HEADER = parse_proxy_ssl_header(
    env.str("DJANGO_SECURE_PROXY_SSL_HEADER", default="HTTP_X_FORWARDED_PROTO,https" if _HARDENED else "")
)
CSRF_TRUSTED_ORIGINS = resolve_csrf_trusted_origins(
    env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[]),
    PUBLIC_BASE_URL,
)

if CONTROL.search(PUBLIC_BASE_URL):
    raise ImproperlyConfigured("PUBLIC_BASE_URL must not contain control or formatting characters.")

# Playtest Lab collection defaults: disabled until explicitly configured.
PLAYTESTS_BUILD_ROOT = env.str("PLAYTESTS_BUILD_ROOT", default="")
PLAYTESTS_X_ACCEL_REDIRECT = env.str("PLAYTESTS_X_ACCEL_REDIRECT", default="").strip()
PLAYTESTS_LOCAL_ONLY = False
PLAYTESTS_COLLECTION_ENABLED = env.bool("PLAYTESTS_COLLECTION_ENABLED", default=False)
PLAYTESTS_ALLOWED_ORIGINS = env.list("PLAYTESTS_ALLOWED_ORIGINS", default=[])
PLAYTESTS_OPERATOR_NAME = env.str("PLAYTESTS_OPERATOR_NAME", default="Playtest Lab operator")
PLAYTESTS_OPERATOR_CONTACT = env.str("PLAYTESTS_OPERATOR_CONTACT", default="") or None
try:
    validate_contact(PLAYTESTS_OPERATOR_CONTACT)
except ValueError as exc:
    raise ImproperlyConfigured("PLAYTESTS_OPERATOR_CONTACT must be an HTTPS or mailto URL.") from exc
if not 1 <= len(PLAYTESTS_OPERATOR_NAME) <= 120 or CONTROL.search(PLAYTESTS_OPERATOR_NAME):
    raise ImproperlyConfigured(
        "PLAYTESTS_OPERATOR_NAME must have 1–120 characters without control or formatting characters."
    )
PLAYTESTS_INGESTION_LIMITS = parse_ingestion_limits(env.str("PLAYTESTS_INGESTION_LIMITS", default=""))
MAINTENANCE_MAX_AGE_MINUTES = resolve_maintenance_max_age(env.str("MAINTENANCE_MAX_AGE_MINUTES", default=""))

# Registration grants limited project management only on an explicitly hosted instance.
PLAYTESTS_CLOUD_ENABLED = env.bool("PLAYTESTS_CLOUD_ENABLED", default=False)
PLAYTESTS_CLOUD_MAX_PROJECTS = env.int("PLAYTESTS_CLOUD_MAX_PROJECTS", default=3)
PLAYTESTS_CLOUD_MAX_PARTICIPANTS = env.int("PLAYTESTS_CLOUD_MAX_PARTICIPANTS", default=100)
if PLAYTESTS_CLOUD_ENABLED:
    if (
        DEBUG
        or not valid_origin(PUBLIC_BASE_URL)
        or urlsplit(PUBLIC_BASE_URL).hostname not in ALLOWED_HOSTS
        or "*" in ALLOWED_HOSTS
        or not (SECURE_SSL_REDIRECT and SESSION_COOKIE_SECURE and CSRF_COOKIE_SECURE)
    ):
        raise ImproperlyConfigured(
            "Cloud requires production HTTPS, secure cookies, SSL redirect and an explicit allowed public hostname."
        )
    if not PLAYTESTS_OPERATOR_CONTACT or not MAINTENANCE_MAX_AGE_MINUTES:
        raise ImproperlyConfigured("Cloud requires PLAYTESTS_OPERATOR_CONTACT and retention checks.")
    if not 1 <= PLAYTESTS_CLOUD_MAX_PROJECTS <= 1000 or not 1 <= PLAYTESTS_CLOUD_MAX_PARTICIPANTS <= 100000:
        raise ImproperlyConfigured("Cloud limits must be 1–1000 projects and 1–100000 participants.")
    EMAIL_HOST = env.str("EMAIL_HOST", default="")
    EMAIL_PORT = env.int("EMAIL_PORT", default=587)
    EMAIL_HOST_USER = env.str("EMAIL_HOST_USER", default="")
    EMAIL_HOST_PASSWORD = env.str("EMAIL_HOST_PASSWORD", default="")
    EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
    EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
    EMAIL_TIMEOUT = 10
    DEFAULT_FROM_EMAIL = env.str("DEFAULT_FROM_EMAIL", default="")
    try:
        validate_email(DEFAULT_FROM_EMAIL)
    except ValidationError as exc:
        raise ImproperlyConfigured("Cloud requires a valid DEFAULT_FROM_EMAIL.") from exc
    if not EMAIL_HOST or not 1 <= EMAIL_PORT <= 65535 or EMAIL_USE_TLS == EMAIL_USE_SSL:
        raise ImproperlyConfigured("Cloud requires an SMTP host and port with either TLS or SSL enabled.")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "playtest_privacy": {
            "()": "apps.playtests.log_filters.PlaytestPrivacyFilter",
        },
    },
    "formatters": {
        "standard": {
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
        "http_console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
            "filters": ["playtest_privacy"],
        },
    },
    "root": {
        "handlers": ["console"],
        "level": env.str("DJANGO_LOG_LEVEL", default="INFO"),
    },
    "loggers": {
        "django.request": {
            "handlers": ["http_console"],
            "level": "WARNING",
            "propagate": False,
        },
        "django.server": {
            "handlers": ["http_console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.security": {
            "handlers": ["http_console"],
            "level": "WARNING",
            "propagate": False,
        },
        "gunicorn.error": {
            "handlers": ["http_console"],
            "level": "INFO",
            "propagate": False,
        },
        "gunicorn.access": {
            "handlers": ["http_console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}


def public_base_url(_request):
    return {
        "PUBLIC_BASE_URL": settings.PUBLIC_BASE_URL,
        "cloud_enabled": settings.PLAYTESTS_CLOUD_ENABLED and not settings.PLAYTESTS_LOCAL_ONLY,
    }
