from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone

from apps.core.models import MaintenanceHeartbeat

from .collection import clear_retention_cache, collection_error
from .errors import IngestionError
from .ingestion import check_collection, receive_batch
from .models import PlaytestEvent, PlaytestRound, PlaytestRun
from .tests import LabFixture


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class CollectionPolicyTests(LabFixture):
    def test_model_and_ingestion_share_admission_and_boundaries(self):
        now = timezone.now()
        self.round.opened_at = now - timedelta(days=1)
        self.round.closes_at = now + timedelta(days=1)
        self.round.collection_paused = False
        self.round.browser_origin = "https://build.example.invalid"
        cases = [
            ("open", {}, {}, now, None),
            ("closed_with_late_uploads", {"closed_at": now}, {}, now, None),
            ("before_deadline", {}, {}, self.round.upload_deadline - timedelta(microseconds=1), None),
            ("at_deadline", {}, {}, self.round.upload_deadline, "collection_closed"),
            ("draft", {"opened_at": None}, {}, now, "collection_paused"),
            ("before_open", {"opened_at": now + timedelta(seconds=1)}, {}, now, "collection_paused"),
            ("paused", {"collection_paused": True}, {}, now, "collection_paused"),
            ("revoked", {"collection_revoked_at": now}, {}, now, "collection_closed"),
            ("disabled", {}, {"is_enabled": False}, now, "collection_paused"),
            ("archived", {}, {"is_enabled": False, "is_archived": True}, now, "collection_paused"),
        ]
        for label, round_values, project_values, at, code in cases:
            with self.subTest(label=label):
                round_ = deepcopy(self.round)
                project = round_.build.project
                for field, value in round_values.items():
                    setattr(round_, field, value)
                for field, value in project_values.items():
                    setattr(project, field, value)
                with patch("apps.playtests.collection.timezone.now", return_value=at):
                    self.assertEqual(round_.accepts_collection, code is None)
                if code:
                    with self.assertRaises(IngestionError) as result:
                        check_collection(round_, project, at, round_.browser_origin)
                    self.assertEqual(result.exception.code, code)
                    self.assertEqual(result.exception.status, 410 if code == "collection_closed" else 503)
                    self.assertEqual(result.exception.retry_after, None if code == "collection_closed" else 120)
                else:
                    check_collection(round_, project, at, round_.browser_origin)

    @override_settings(PLAYTESTS_COLLECTION_ENABLED=False)
    def test_global_pause_also_applies_to_direct_ingestion_checks(self):
        self.assertFalse(self.round.accepts_collection)
        with self.assertRaises(IngestionError) as result:
            check_collection(self.round, self.lab, timezone.now(), None)
        self.assertEqual(result.exception.code, "collection_paused")
        self.assertEqual(result.exception.retry_after, 120)
        with self.assertRaises(IngestionError):
            receive_batch({"collection_id": str(self.round.collection_id)})
        self.assertEqual(PlaytestRun.objects.count(), 0)

    def test_origin_denial_precedes_round_rejection(self):
        self.round.collection_revoked_at = timezone.now()
        self.round.browser_origin = "https://build.example.invalid"
        with self.assertRaises(IngestionError) as result:
            check_collection(self.round, self.lab, timezone.now(), "https://other.example.invalid")
        self.assertEqual(result.exception.status, 403)
        self.assertEqual(collection_error(self.round).status, 410)

    def test_pause_after_initial_admission_is_rechecked_before_persistence(self):
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.collection_paused = False
        self.round.save()
        self.round.open()
        payload = json.loads(
            (Path(__file__).resolve().parents[2] / "contracts/playtests/v1/fixtures/new-run.json").read_text()
        )
        payload.update(
            collection_id=str(self.round.collection_id), round_id=str(self.round.pk), build_id=str(self.build.pk)
        )

        def pause_after_admission(*args):
            check_collection(*args)
            PlaytestRound.objects.filter(pk=self.round.pk).update(collection_paused=True)

        with patch("apps.playtests.receiver.check_collection", side_effect=pause_after_admission):
            response = self.client.post(
                "/api/playtests/v1/batches/", json.dumps(payload), content_type="application/json"
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"], "collection_paused")
        self.assertEqual(PlaytestRun.objects.count(), 0)
        self.assertEqual(PlaytestEvent.objects.count(), 0)

    def test_retention_failure_after_initial_admission_is_rechecked_under_lock(self):
        self.addCleanup(clear_retention_cache)
        self.round.closes_at = timezone.now() + timedelta(days=1)
        self.round.collection_paused = False
        self.round.save()
        self.round.open()
        payload = json.loads(
            (Path(__file__).resolve().parents[2] / "contracts/playtests/v1/fixtures/new-run.json").read_text()
        )
        payload.update(
            collection_id=str(self.round.collection_id), round_id=str(self.round.pk), build_id=str(self.build.pk)
        )

        def fail_retention_after_admission(*args):
            check_collection(*args)
            MaintenanceHeartbeat.objects.filter(name="purge_playtests").update(last_failures="purge_batch_failed")
            clear_retention_cache()

        with patch("apps.playtests.receiver.check_collection", side_effect=fail_retention_after_admission):
            response = self.client.post(
                "/api/playtests/v1/batches/", json.dumps(payload), content_type="application/json"
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"], "collection_paused")
        self.assertEqual(response["Retry-After"], "120")
        self.assertEqual(PlaytestRun.objects.count(), 0)
        self.assertEqual(PlaytestEvent.objects.count(), 0)
