from datetime import timedelta
from io import StringIO
import json
import logging
from unittest.mock import patch

from django.core.management import call_command
from django.db import DatabaseError
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.core.models import MaintenanceHeartbeat
from .log_filters import PlaytestPrivacyFilter
from .models import PlaytestRun, PlaytestTrafficHour
from .operations import observe, snapshot
from .tests import LabFixture


class PrivacyLoggingTests(SimpleTestCase):
    def test_private_http_paths_and_exception_values_are_not_logged(self):
        record = logging.LogRecord("django.request", logging.ERROR, __file__, 1, "Failed: %s", ("/playtests/review/projects/private-id/",), (ValueError, ValueError("secret-payload"), None))
        record.request = RequestFactory().get("/playtests/review/projects/private-id/")
        record.status_code = 500
        PlaytestPrivacyFilter().filter(record)
        self.assertEqual(record.getMessage(), "playtest_http_response status=500")
        self.assertIsNone(record.exc_info)
        public = logging.LogRecord("django.request", logging.INFO, __file__, 1, "Public %s", ("/healthz/",), None)
        PlaytestPrivacyFilter().filter(public)
        self.assertEqual(public.getMessage(), "Public /healthz/")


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
            observe(method="POST", status=status, received_bytes=100, accepted_events=5 if status == 201 else 0,
                    accepted_payload_bytes=250 if status == 201 else 0, duration_ms=80)
        row = PlaytestTrafficHour.objects.get()
        self.assertEqual((row.requests, row.accepted_events, row.duplicates, row.conflicts, row.throttled), (4, 5, 1, 1, 1))
        self.assertEqual(row.lt100, 4)
        self.assertEqual(snapshot()["traffic_last_24_hours"]["p95_bucket_upper_ms"], 100)
        with patch("apps.playtests.operations.PlaytestTrafficHour.objects.get_or_create", side_effect=DatabaseError("sensitive")):
            observe(method="POST", status=201, received_bytes=1, accepted_events=1, accepted_payload_bytes=1, duration_ms=1)
        self.assertEqual(PlaytestTrafficHour.objects.count(), 1)

    @override_settings(MAINTENANCE_MAX_AGE_MINUTES=15)
    def test_readyz_surfaces_retention_without_exposing_counts_or_ids(self):
        from .models import PlaytestTester
        tester = PlaytestTester.objects.create(round=self.round, client_id="00000000-0000-4000-8000-000000000001")
        PlaytestRun.objects.create(project=self.lab, round=self.round, tester=tester, client_id="00000000-0000-4000-8000-000000000002", coverage="partial", expires_at=timezone.now() - timedelta(hours=1))
        MaintenanceHeartbeat.objects.create(name="run_maintenance", last_run_at=timezone.now())
        response = self.client.get(reverse("core:readyz"))
        self.assertEqual(response.status_code, 503)
        self.assertIn("playtest_purge_stale", response.json()["problems"])
        self.assertIn("playtest_retention_backlog", response.json()["problems"])
        self.assertNotIn(str(tester.client_id), response.content.decode())
        self.assertEqual(self.client.get(reverse("core:healthz")).status_code, 200)
