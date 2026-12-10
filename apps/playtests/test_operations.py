from datetime import timedelta
from io import StringIO
import json
import logging
from unittest.mock import patch

from django.conf import settings
from django.core.checks import Tags, run_checks
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connection
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.core.models import MaintenanceHeartbeat

from .log_filters import PlaytestPrivacyFilter
from .models import (
    PlaytestRateWindow,
    PlaytestReceipt,
    PlaytestRun,
    PlaytestRunState,
    PlaytestTester,
    PlaytestTrafficHour,
)
from .operations import observe, postgres_relation_tables, snapshot
from .tests import LabFixture


class _MemoryHandler(logging.Handler):
    def __init__(self, filters):
        super().__init__()
        self.messages = []
        self.records = []
        for log_filter in filters:
            self.addFilter(log_filter)

    def emit(self, record):
        self.records.append(record)
        self.messages.append(self.format(record))


class PrivacyLoggingTests(SimpleTestCase):
    def test_private_http_paths_and_exception_values_are_not_logged(self):
        record = logging.LogRecord(
            "django.request",
            logging.ERROR,
            __file__,
            1,
            "Failed: %s",
            ("/playtests/review/projects/private-id/",),
            (ValueError, ValueError("secret-payload"), None),
        )
        record.request = RequestFactory().get("/playtests/review/projects/private-id/")
        record.status_code = 500
        PlaytestPrivacyFilter().filter(record)
        self.assertEqual(record.getMessage(), "playtest_http_response status=500")
        self.assertIsNone(record.exc_info)
        public = logging.LogRecord("django.request", logging.INFO, __file__, 1, "Public %s", ("/healthz/",), None)
        PlaytestPrivacyFilter().filter(public)
        self.assertEqual(public.getMessage(), "Public /healthz/")

    def test_configured_logging_pipeline_installs_privacy_filter_on_http_loggers(self):
        for logger_name in ("django.request", "django.server", "django.security", "gunicorn.error", "gunicorn.access"):
            with self.subTest(logger=logger_name):
                self.assertIn(logger_name, settings.LOGGING["loggers"])
                logger = logging.getLogger(logger_name)
                self.assertFalse(logger.propagate)
                filters = [f for handler in logger.handlers for f in handler.filters]
                self.assertTrue(
                    any(isinstance(f, PlaytestPrivacyFilter) for f in filters),
                    f"{logger_name} is missing PlaytestPrivacyFilter",
                )

    def test_django_request_pipeline_scrubs_real_404_on_private_path(self):
        logger = logging.getLogger("django.request")
        configured_filters = [f for handler in logger.handlers for f in handler.filters]
        capture = _MemoryHandler(configured_filters)
        original_handlers = list(logger.handlers)
        logger.handlers = [capture]
        try:
            secret_project = "11111111-2222-4333-8444-555555555555"
            secret_tester = "99999999-8888-4777-8666-555555555555"
            response = self.client.get(f"/playtests/nonexistent/{secret_project}/?tester={secret_tester}")
            self.assertEqual(response.status_code, 404)
        finally:
            logger.handlers = original_handlers

        self.assertTrue(capture.messages)
        joined = "\n".join(capture.messages)
        self.assertIn("playtest_http_response status=404", joined)
        self.assertNotIn(secret_project, joined)
        self.assertNotIn(secret_tester, joined)

    def test_gunicorn_access_and_server_pipelines_scrub_private_paths(self):
        for logger_name, msg, args in (
            (
                "django.server",
                '"%s" %s %s',
                ("GET /playtests/review/projects/secret-proj/?tester=secret-tester HTTP/1.1", "200", "42"),
            ),
            (
                "gunicorn.access",
                '%(h)s "%(r)s" %(s)s',
                {
                    "h": "127.0.0.1",
                    "U": "/api/playtests/v1/batches/",
                    "r": "POST /api/playtests/v1/batches/?leak=secret HTTP/1.1",
                    "s": "201",
                },
            ),
            (
                "gunicorn.error",
                "Error handling /playtests/review/projects/secret-proj/ request",
                (),
            ),
        ):
            with self.subTest(logger=logger_name):
                logger = logging.getLogger(logger_name)
                configured_filters = [f for handler in logger.handlers for f in handler.filters]
                capture = _MemoryHandler(configured_filters)
                original_handlers = list(logger.handlers)
                logger.handlers = [capture]
                try:
                    logger.info(msg, *args) if isinstance(args, tuple) else logger.info(msg, args)
                finally:
                    logger.handlers = original_handlers

                self.assertEqual(len(capture.messages), 1)
                self.assertIn("playtest_http_response", capture.messages[0])
                self.assertNotIn("secret", capture.messages[0])
                self.assertNotIn("/playtests/", capture.messages[0])
                self.assertNotIn("/api/playtests/", capture.messages[0])
                if logger_name == "gunicorn.access":
                    self.assertIn("status=201", capture.messages[0])

    def test_private_referer_on_static_or_non_private_request_is_scrubbed(self):
        proj_id = "11111111-2222-4333-8444-555555555555"
        tester_id = "99999999-8888-4777-8666-555555555555"
        private_referer = f"https://playtests.example.com/playtests/review/projects/{proj_id}/?tester={tester_id}"

        gunicorn_logger = logging.getLogger("gunicorn.access")
        configured_filters = [f for handler in gunicorn_logger.handlers for f in handler.filters]
        capture = _MemoryHandler(configured_filters)
        original_handlers = list(gunicorn_logger.handlers)
        gunicorn_logger.handlers = [capture]
        try:
            gunicorn_logger.info(
                '%(h)s "%(r)s" %(s)s "%(f)s"',
                {
                    "h": "127.0.0.1",
                    "U": "/static/css/playtests.css",
                    "r": "GET /static/css/playtests.css HTTP/1.1",
                    "s": "200",
                    "f": private_referer,
                },
            )
        finally:
            gunicorn_logger.handlers = original_handlers

        self.assertEqual(len(capture.messages), 1)
        self.assertEqual(capture.messages[0], "playtest_http_response status=200")
        self.assertNotIn(proj_id, capture.messages[0])
        self.assertNotIn(tester_id, capture.messages[0])

        record = logging.LogRecord(
            "django.request", logging.WARNING, __file__, 1, "Not Found: %s", ("/static/x.css",), None
        )
        record.request = RequestFactory().get("/static/x.css", HTTP_REFERER=private_referer)
        record.status_code = 404
        PlaytestPrivacyFilter().filter(record)
        self.assertEqual(record.getMessage(), "playtest_http_response status=404")
        self.assertNotIn(proj_id, record.getMessage())
        self.assertNotIn(tester_id, record.getMessage())


class OperationalAccessTests(LabFixture):
    def test_diagnostics_require_operator_not_just_assignment(self):
        route = reverse("playtests:operations")
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(route).status_code, 403)
        self.client.force_login(self.operator)
        response = self.client.get(route)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("traffic_last_24_hours", response.json())
        self.assertNotIn(str(self.lab.pk), response.content.decode())

    def test_status_command_is_read_only_and_reports_missing_purge(self):
        from .models import PlaytestTester

        PlaytestTester.objects.create(round=self.round, client_id="00000000-0000-4000-8000-000000000001")
        output = StringIO()
        call_command("playtest_status", stdout=output)
        self.assertEqual(json.loads(output.getvalue())["retention"]["orphan_testers"], 1)
        self.assertFalse(MaintenanceHeartbeat.objects.exists())
        self.assertFalse(PlaytestTrafficHour.objects.exists())

    def test_observation_is_atomic_and_failure_does_not_poison_transaction(self):
        for status in (201, 200, 409, 429):
            observe(
                method="POST",
                status=status,
                received_bytes=100,
                accepted_events=5 if status == 201 else 0,
                accepted_payload_bytes=250 if status == 201 else 0,
                duration_ms=80,
            )
        row = PlaytestTrafficHour.objects.get()
        self.assertEqual(
            (row.requests, row.accepted_events, row.duplicates, row.conflicts, row.throttled), (4, 5, 1, 1, 1)
        )
        self.assertEqual(row.lt100, 4)
        self.assertEqual(snapshot()["traffic_last_24_hours"]["p95_bucket_upper_ms"], 100)
        with patch(
            "apps.playtests.operations.PlaytestTrafficHour.objects.get_or_create",
            side_effect=DatabaseError("sensitive"),
        ):
            observe(
                method="POST", status=201, received_bytes=1, accepted_events=1, accepted_payload_bytes=1, duration_ms=1
            )
        self.assertEqual(PlaytestTrafficHour.objects.count(), 1)

    @override_settings(MAINTENANCE_MAX_AGE_MINUTES=15)
    def test_readyz_surfaces_retention_without_exposing_counts_or_ids(self):
        from .models import PlaytestTester

        tester = PlaytestTester.objects.create(round=self.round, client_id="00000000-0000-4000-8000-000000000001")
        PlaytestRun.objects.create(
            project=self.lab,
            round=self.round,
            tester=tester,
            client_id="00000000-0000-4000-8000-000000000002",
            coverage="partial",
            expires_at=timezone.now() - timedelta(hours=1),
        )
        MaintenanceHeartbeat.objects.create(name="unrelated_job", last_run_at=timezone.now())
        response = self.client.get(reverse("readyz"))
        self.assertEqual(response.status_code, 503)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("playtest_purge_stale", response.json()["problems"])
        self.assertIn("playtest_retention_backlog", response.json()["problems"])
        self.assertNotIn(str(tester.client_id), response.content.decode())
        health = self.client.get(reverse("healthz"))
        self.assertEqual(health.status_code, 200)
        self.assertIn("no-store", health["Cache-Control"])

    @override_settings(MAINTENANCE_MAX_AGE_MINUTES=1500, PLAYTESTS_COLLECTION_ENABLED=True)
    def test_readyz_returns_structured_503_on_database_outage_never_500(self):
        with patch("apps.playtests.health.connection.cursor", side_effect=DatabaseError("connection refused")):
            response = self.client.get(reverse("readyz"))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "degraded", "problems": ["database_unavailable"]})
        self.assertNotIn("connection refused", response.content.decode())

        with patch("apps.playtests.health.retention_problems", side_effect=DatabaseError("lost connection")):
            response = self.client.get(reverse("readyz"))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "degraded", "problems": ["database_unavailable"]})

    @override_settings(PLAYTESTS_COLLECTION_ENABLED=True, MAINTENANCE_MAX_AGE_MINUTES=1500)
    def test_readyz_fails_when_collection_enabled_and_no_purge_heartbeat_exists(self):
        response = self.client.get(reverse("readyz"))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "degraded", "problems": ["playtest_purge_stale"]})

        now = timezone.now()
        MaintenanceHeartbeat.objects.create(name="purge_playtests", last_run_at=now, last_success_at=now)
        ok_response = self.client.get(reverse("readyz"))
        self.assertEqual(ok_response.status_code, 200)
        self.assertEqual(ok_response.json(), {"status": "ok", "problems": []})

    @override_settings(PLAYTESTS_COLLECTION_ENABLED=False, MAINTENANCE_MAX_AGE_MINUTES=1500)
    def test_readyz_and_status_check_guard_retention_when_collection_disabled_with_stored_data(self):
        # Empty instance with collection disabled stays healthy.
        empty_response = self.client.get(reverse("readyz"))
        self.assertEqual(empty_response.status_code, 200)
        call_command("playtest_status", check=True, stdout=StringIO())

        # As soon as a tester or run exists, missing purge heartbeat degrades readiness even with collection off.
        tester = PlaytestTester.objects.create(round=self.round, client_id="00000000-0000-4000-8000-000000000001")
        tester_only = self.client.get(reverse("readyz"))
        self.assertEqual(tester_only.status_code, 503)
        self.assertEqual(tester_only.json()["problems"], ["playtest_purge_stale"])

        PlaytestRun.objects.create(
            project=self.lab,
            round=self.round,
            tester=tester,
            client_id="00000000-0000-4000-8000-000000000002",
            coverage="partial",
            expires_at=timezone.now() + timedelta(days=30),
        )
        degraded = self.client.get(reverse("readyz"))
        self.assertEqual(degraded.status_code, 503)
        self.assertEqual(degraded.json()["problems"], ["playtest_purge_stale"])
        with self.assertRaises(CommandError):
            call_command("playtest_status", check=True, stdout=StringIO())

        now = timezone.now()
        MaintenanceHeartbeat.objects.create(name="purge_playtests", last_run_at=now, last_success_at=now)
        recovered = self.client.get(reverse("readyz"))
        self.assertEqual(recovered.status_code, 200)
        call_command("playtest_status", check=True, stdout=StringIO())

        # Expired run older than cutoff still triggers retention backlog even with collection disabled.
        PlaytestRun.objects.update(expires_at=now - timedelta(days=3))
        backlog = self.client.get(reverse("readyz"))
        self.assertEqual(backlog.status_code, 503)
        self.assertIn("playtest_retention_backlog", backlog.json()["problems"])

    def test_snapshot_postgres_size_metrics_include_run_state_and_internal_tables(self):
        tables = postgres_relation_tables()
        for model in (PlaytestRun, PlaytestRunState, PlaytestReceipt, PlaytestRateWindow):
            self.assertIn(model._meta.db_table, tables)
        if connection.vendor == "postgresql":
            data = snapshot()
            self.assertIsInstance(data["stored"]["postgres_relations_bytes"], int)
            self.assertGreater(data["stored"]["postgres_relations_bytes"], 0)

    def test_open_round_origin_system_check_warns_when_missing_from_allowlist(self):
        self.round.collection_paused = False
        self.round.browser_origin = "https://html-classic.itch.zone"
        self.round.save()
        with override_settings(PLAYTESTS_COLLECTION_ENABLED=True, PLAYTESTS_ALLOWED_ORIGINS=[]):
            warnings = [
                item for item in run_checks(databases=["default"], tags=[Tags.security]) if item.id == "playtests.W001"
            ]
            self.assertEqual(len(warnings), 1)
            self.assertIn("https://html-classic.itch.zone", warnings[0].msg)
        with override_settings(
            PLAYTESTS_COLLECTION_ENABLED=True,
            PLAYTESTS_ALLOWED_ORIGINS=["https://html-classic.itch.zone"],
        ):
            warnings = [
                item for item in run_checks(databases=["default"], tags=[Tags.security]) if item.id == "playtests.W001"
            ]
            self.assertEqual(warnings, [])

    def test_root_redirects_to_playtests(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/playtests/")
