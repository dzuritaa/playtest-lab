"""Bounded retention and summary maintenance for cron and long-running workers."""

import argparse
import json
import os
import signal
from threading import Event

from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections, connection
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.playtests import distribution, operations, retention, summaries

MAINTENANCE_ADVISORY_LOCK_KEY = 84729164501928374


def _try_acquire_advisory_lock() -> bool:
    if connection.vendor != "postgresql":
        return True
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [MAINTENANCE_ADVISORY_LOCK_KEY])
        row = cursor.fetchone()
        return bool(row and row[0])


def _release_advisory_lock() -> None:
    if connection.vendor != "postgresql":
        return
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [MAINTENANCE_ADVISORY_LOCK_KEY])
    except DatabaseError:
        pass


def _typed_number(kind, env_name):
    def parse(value):
        if isinstance(value, bool):
            raise argparse.ArgumentTypeError(f"{env_name}: expected {kind.__name__}, got boolean")
        try:
            return kind(value)
        except (TypeError, ValueError) as exc:
            raise argparse.ArgumentTypeError(f"{env_name}: expected {kind.__name__}, got {value!r}") from exc

    return parse


def clear_expired_sessions():
    # A cycle covers an hour of maximum signup traffic plus expired logins.
    expired = Session.objects.filter(expire_date__lt=timezone.now())
    for _batch in range(4):
        keys = list(expired.order_by("expire_date").values_list("pk", flat=True)[:500])
        # Recheck expiry when deleting in case a concurrent request renewed a session.
        expired.filter(pk__in=keys).delete()
        if len(keys) < 500:
            break


class Command(BaseCommand):
    help = _("Apply bounded purge and summary passes, then check retention readiness. Defaults to --once.")

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--once", action="store_true", help=_("Run one maintenance cycle (default)."))
        mode.add_argument("--loop", action="store_true", help=_("Repeat cycles until SIGTERM or SIGINT."))
        parser.add_argument(
            "--advisory-lock",
            action="store_true",
            help=_("Acquire a PostgreSQL session advisory lock per cycle so multiple replicas do not overlap."),
        )
        for flags, dest, env, default, kind in (
            (("--purge-limit",), "purge_limit", "PURGE_LIMIT", 25, int),
            (("--purge-batch-size",), "purge_batch_size", "PURGE_BATCH_SIZE", 1, int),
            (("--purge-time-budget",), "purge_time_budget", "PURGE_TIME_BUDGET", 15, float),
            (("--purge-max-passes",), "purge_max_passes", "PURGE_MAX_PASSES", 20, int),
            (("--summary-max-passes",), "summary_max_passes", "SUMMARY_MAX_PASSES", 20, int),
            (("--limit", "--summary-limit"), "limit", "SUMMARY_LIMIT", 100, int),
            (("--time-budget", "--summary-time-budget"), "time_budget", "SUMMARY_TIME_BUDGET", 15, float),
            (("--interval-seconds",), "interval_seconds", "MAINTENANCE_INTERVAL_SECONDS", 3600, float),
        ):
            raw_env = (os.environ.get(env) or "").strip()
            parser.add_argument(
                *flags,
                dest=dest,
                type=_typed_number(kind, env),
                default=raw_env or default,
                help=_("Default: %(env)s or %(default)s.") % {"env": env, "default": default},
            )

    def handle(self, *args, **options):
        bounds = {
            "purge_limit": (1, 1000),
            "purge_batch_size": (1, 10),
            "purge_time_budget": (0, 120),
            "purge_max_passes": (1, 1000),
            "summary_max_passes": (1, 1000),
            "limit": (1, 1000),
            "time_budget": (0, 120),
            "interval_seconds": (1, 86400),
        }
        for name, (low, high) in bounds.items():
            value = options[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise CommandError(f"{name}: expected number, got {value!r}")
            if not low <= value <= high or (low == 0 and value == 0):
                raise CommandError(f"{name}: out of bounds ({low}, {high})")
        stop = Event()
        previous = {}
        if options["loop"]:
            for sig in (signal.SIGTERM, signal.SIGINT):
                previous[sig] = signal.signal(sig, lambda *_: stop.set())
        try:
            while not stop.is_set():
                close_old_connections()
                failed = False
                try:
                    if options["advisory_lock"]:
                        try:
                            acquired = _try_acquire_advisory_lock()
                        except DatabaseError as exc:
                            self.warning(f"playtest_maintenance_lock_unavailable type={type(exc).__name__}")
                            failed = True
                            acquired = False
                        else:
                            if not acquired:
                                self.stdout.write(json.dumps({"skipped": "advisory_lock_held"}))
                        if acquired:
                            try:
                                failed = self.cycle(options, stop)
                            finally:
                                _release_advisory_lock()
                    else:
                        failed = self.cycle(options, stop)
                finally:
                    close_old_connections()
                if not options["loop"]:
                    if failed:
                        raise CommandError("playtest_maintenance_failed; inspect warnings and playtest_status.")
                    return
                stop.wait(options["interval_seconds"])
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)

    def warning(self, code):
        self.stderr.write(f"WARNING: {code}")

    def cycle(self, options, stop):
        failed = False
        for _pass in range(options["purge_max_passes"]):
            if stop.is_set():
                return failed
            try:
                result = retention.purge(
                    apply=True,
                    limit=options["purge_limit"],
                    batch_size=options["purge_batch_size"],
                    time_budget=options["purge_time_budget"],
                )
                self.stdout.write(json.dumps(result))
                if result["complete"]:
                    break
                if result.get("progressing"):
                    stop.wait(1)
                    continue
                self.warning("playtest_purge_failed")
            except Exception as exc:
                self.warning(f"playtest_purge_unavailable type={type(exc).__name__}")
            failed = True
            stop.wait(2)
        after = 0
        for _pass in range(options["summary_max_passes"]):
            if stop.is_set():
                return failed
            try:
                result = summaries.rebuild(
                    apply=True, limit=options["limit"], time_budget=options["time_budget"], after=after
                )
                self.stdout.write(json.dumps(result))
                if result.get("failed") or result.get("failed_total"):
                    self.warning("playtest_summary_rebuild_failed")
                if result["next_after"] is None or result["complete"] is True:
                    break
                after = result["next_after"]
            except Exception as exc:
                self.warning(f"playtest_summary_rebuild_unavailable type={type(exc).__name__}")
                stop.wait(2)
        else:
            self.warning("playtest_summary_rebuild_incomplete")
        if not stop.is_set():
            try:
                clear_expired_sessions()
            except DatabaseError as exc:
                failed = True
                self.warning(f"playtest_session_cleanup_unavailable type={type(exc).__name__}")
            try:
                distribution.cleanup_expired_archives()
            except DatabaseError as exc:
                failed = True
                self.warning(f"playtest_archive_cleanup_unavailable type={type(exc).__name__}")
        try:
            problems = operations.retention_problems()
            if problems:
                failed = True
                for problem in problems:
                    self.warning(problem)
        except Exception as exc:
            failed = True
            self.warning(f"playtest_retention_unavailable type={type(exc).__name__}")
        return failed
