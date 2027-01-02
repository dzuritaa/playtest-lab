#!/bin/sh
set -eu

is_truthy() {
    case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
        1|true|yes|on) return 0 ;;
        *) return 1 ;;
    esac
}

if is_truthy "${PLAYTESTS_AUTO_MIGRATE:-}"; then
    python manage.py migrate --noinput
fi

if is_truthy "${PLAYTESTS_EMBEDDED_MAINTENANCE:-}"; then
    maint_pid=""
    web_pid=""
    stopped=0

    cleanup() {
        stopped=1
        if [ -n "$web_pid" ]; then
            kill -TERM "$web_pid" 2>/dev/null || true
        fi
        if [ -n "$maint_pid" ]; then
            kill -TERM "$maint_pid" 2>/dev/null || true
        fi
    }

    trap cleanup TERM INT

    DJANGO_CONN_MAX_AGE=0 python manage.py playtest_maintenance --loop --advisory-lock &
    maint_pid=$!

    gunicorn config.wsgi:application -c config/gunicorn.conf.py &
    web_pid=$!

    rc=0
    wait "$web_pid" || rc=$?
    if [ "$stopped" -eq 1 ]; then
        wait "$web_pid" 2>/dev/null || rc=$?
    fi
    if [ -n "$maint_pid" ]; then
        kill -TERM "$maint_pid" 2>/dev/null || true
        wait "$maint_pid" 2>/dev/null || true
    fi
    exit "$rc"
fi

exec gunicorn config.wsgi:application -c config/gunicorn.conf.py
