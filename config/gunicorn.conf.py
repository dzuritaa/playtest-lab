"""Gunicorn configuration for Playtest Lab."""

from collections.abc import Mapping
import os


def resolve_bind(env: Mapping[str, str] = os.environ) -> str:
    explicit = (env.get("GUNICORN_BIND") or "").strip()
    if explicit:
        return explicit
    port = (env.get("PORT") or "").strip()
    return f"0.0.0.0:{port or '8000'}"


bind = resolve_bind()
workers = int(os.environ.get("GUNICORN_WORKERS", "2"))
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "30"))
graceful_timeout = int(os.environ.get("GUNICORN_GRACEFUL_TIMEOUT", "30"))
keepalive = int(os.environ.get("GUNICORN_KEEPALIVE", "5"))

# Trusted reverse-proxy IP/CIDR for Gunicorn's forwarded-header parsing (wsgi.url_scheme / REMOTE_ADDR).
# In Docker bridge networking behind host Nginx, set this to the bridge gateway IP/subnet (not 127.0.0.1).
# Note: forwarded_allow_ips does NOT shield Django's SECURE_PROXY_SSL_HEADER from spoofing; network isolation
# (loopback bind + proxy overwriting X-Forwarded-Proto) is the real safeguard.
forwarded_allow_ips = os.environ.get("GUNICORN_FORWARDED_ALLOW_IPS", "127.0.0.1")

accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("DJANGO_LOG_LEVEL", "info").lower()

logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "playtest_privacy": {
            "()": "apps.playtests.log_filters.PlaytestPrivacyFilter",
        },
    },
    "formatters": {
        "generic": {
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "generic",
            "stream": "ext://sys.stdout",
        },
        "error_console": {
            "class": "logging.StreamHandler",
            "formatter": "generic",
            "filters": ["playtest_privacy"],
            "stream": "ext://sys.stderr",
        },
        "access_console": {
            "class": "logging.StreamHandler",
            "formatter": "generic",
            "filters": ["playtest_privacy"],
            "stream": "ext://sys.stdout",
        },
    },
    "root": {
        "level": loglevel.upper(),
        "handlers": ["console"],
    },
    "loggers": {
        "gunicorn.error": {
            "level": loglevel.upper(),
            "handlers": ["error_console"],
            "propagate": False,
            "qualname": "gunicorn.error",
        },
        "gunicorn.access": {
            "level": "INFO",
            "handlers": ["access_console"],
            "propagate": False,
            "qualname": "gunicorn.access",
        },
    },
}
