"""Upgrade the published v0.9.0-beta schema with populated historical models."""

import ast
from datetime import timedelta
import importlib
import json
from pathlib import Path
import uuid

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.utils import timezone

from .comments import redact as live_redact
from .contract import ROOT, compact
from .contract_limits import LIMITS
from .ingestion import canonical, digest
from .tests import healthy_purge


@override_settings(PLAYTESTS_COLLECTION_ENABLED=True)
class PublishedUpgradeTests(TransactionTestCase):
    def migrate_head(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        return executor.loader.project_state().apps

    def test_published_rows_relationships_and_ingestion_survive(self):
        self.addCleanup(self.migrate_head)
        executor = MigrationExecutor(connection)
        baseline = [("alumni", "0001_initial"), ("playtests", "0001_initial")]
        executor.migrate([*baseline, ("registry", None)])
        historical = MigrationExecutor(connection)
        old = historical.loader.project_state(list(historical.loader.applied_migrations)).apps
        self.assertNotIn("registry_project", connection.introspection.table_names())
        self.assertIn("alumni_project", connection.introspection.table_names())
        self.assertNotIn("comments_enabled", [f.name for f in old.get_model("playtests", "PlaytestRound")._meta.fields])
        now = timezone.now()
        user = old.get_model("auth", "User").objects.create(username="legacy-operator", last_login=now)
        studio = old.get_model("alumni", "Studio").objects.create(name="Legacy studio", slug="legacy", owner=user)
        studio.members.add(user)
        game = old.get_model("alumni", "Project").objects.create(studio=studio, title="Legacy game", slug="game")

        def model(name):
            return old.get_model("playtests", name)

        project = model("PlaytestProject").objects.create(project=game, is_enabled=True)
        model("PlaytestMembership").objects.create(project=project, user=user, role="reviewer")
        build = model("PlaytestBuild").objects.create(
            project=project,
            label="Published build",
            source_revision="v0.9.0-beta",
            adapter="awakening-1",
            ruleset="alignment-1",
        )
        round_ = model("PlaytestRound").objects.create(
            build=build,
            label="Published round",
            question="Do players explore?",
            collection_paused=False,
            opened_at=now - timedelta(days=1),
            closes_at=now + timedelta(days=1),
        )
        follow_up = model("PlaytestRound").objects.create(build=build, label="Follow-up", question="Try again?")
        batch = json.loads((ROOT / "v1/fixtures/new-run.json").read_text())
        batch.update(collection_id=str(round_.collection_id), round_id=str(round_.pk), build_id=str(build.pk))
        tester = model("PlaytestTester").objects.create(round=round_, client_id=batch["tester_id"])
        run = model("PlaytestRun").objects.create(
            project=project,
            round=round_,
            tester=tester,
            client_id=batch["run_id"],
            coverage="from_start",
            first_received_at=now - timedelta(hours=3),
            expires_at=now + timedelta(days=100),
            summary={"legacy": True},
            summary_version="legacy",
        )
        session = model("PlaytestSession").objects.create(run=run, client_id=batch["session_id"])
        size = 0
        for event in batch["events"][:2]:
            event_size = len(canonical(event))
            size += event_size
            model("PlaytestEvent").objects.create(
                run=run,
                session=session,
                client_id=event["event_id"],
                sequence=event["sequence"],
                content_hash=digest({"session_id": batch["session_id"], "event": event}),
                payload=event,
                size_bytes=event_size,
            )
        plain = model("PlaytestComment").objects.create(
            run=run, client_id=uuid.uuid4(), text="Players explored the map."
        )
        # v0.9.0-beta stored comments verbatim, charged their wire size and kept no hash.
        legacy_batch = {
            **batch,
            "batch_id": str(uuid.uuid4()),
            "events": batch["events"][:2],
            "comment": {"comment_id": str(uuid.uuid4()), "text": "Write me at player@example.invalid, thanks"},
        }
        contact = model("PlaytestComment").objects.create(
            run=run, client_id=legacy_batch["comment"]["comment_id"], text=legacy_batch["comment"]["text"]
        )
        receipt = model("PlaytestReceipt").objects.create(
            project=project,
            run=run,
            batch_id=legacy_batch["batch_id"],
            content_hash=digest(legacy_batch),
            accepted_events=2,
            accepted_comment=True,
            received_at=now - timedelta(hours=1),
        )
        comment_bytes = len(canonical(legacy_batch["comment"])) + len(
            canonical({"comment_id": str(plain.client_id), "text": plain.text})
        )
        model("PlaytestBudget").objects.create(
            project=project,
            quota_day=now.date(),
            daily_events=2,
            retained_events=2,
            daily_bytes=size + 256 + comment_bytes,
            retained_bytes=size + 256 + comment_bytes,
        )
        model("PlaytestDecision").objects.create(
            round=round_,
            created_by=user,
            question="Was exploration clear?",
            evidence_summary="Some exploration",
            limitations="Small sample",
            decision="Try a clearer route",
            follow_up_plan="Repeat the round",
            evidence_run=run,
            evidence_attached=True,
            follow_up_build=build,
            follow_up_round=follow_up,
        )
        # Content types are normally created by post_migrate, outside MigrationExecutor.
        # Recreate a published permission grant to check the app-label transition too.
        ct, _ = old.get_model("contenttypes", "ContentType").objects.get_or_create(app_label="alumni", model="studio")
        permission, _ = old.get_model("auth", "Permission").objects.get_or_create(
            content_type=ct,
            codename="change_studio",
            defaults={"name": "Can change studio"},
        )
        user.user_permissions.add(permission)
        names = [
            "PlaytestProject",
            "PlaytestMembership",
            "PlaytestBuild",
            "PlaytestRound",
            "PlaytestTester",
            "PlaytestRun",
            "PlaytestSession",
            "PlaytestEvent",
            "PlaytestComment",
            "PlaytestReceipt",
            "PlaytestBudget",
            "PlaytestDecision",
        ]
        snapshots = [
            ("registry", "Studio", list(old.get_model("alumni", "Studio").objects.values("id", "name", "slug"))),
            ("registry", "Project", list(old.get_model("alumni", "Project").objects.values())),
        ]
        # The contact comment and the budget change on purpose; they are checked below.
        snapshots.extend(
            ("playtests", name, list(model(name).objects.exclude(pk=contact.pk).values()))
            for name in names
            if name != "PlaytestBudget"
        )
        grants = list(user.user_permissions.values_list("pk", flat=True))

        current = self.migrate_head()
        from .erasure_keys import tester_erasure_hash

        self.assertEqual(
            current.get_model("playtests", "PlaytestTester").objects.get(pk=tester.pk).erasure_hash,
            tester_erasure_hash(round_.pk, tester.client_id),
        )
        self.assertEqual(
            current.get_model("playtests", "PlaytestProject").objects.get(pk=project.pk).ingestion_limits, {}
        )
        for app, name, rows in snapshots:
            upgraded = current.get_model(app, name)
            for row in rows:
                with self.subTest(model=name, pk=row["id"]):
                    self.assertEqual(upgraded.objects.filter(pk=row["id"]).values(*row).get(), row)
        # Studio owner/members were GTC leftovers that never granted access; they are dropped.
        self.assertFalse(
            any(table.startswith("registry_studio_members") for table in connection.introspection.table_names())
        )
        self.assertEqual(
            list(
                current.get_model("auth", "User").objects.get(pk=user.pk).user_permissions.values_list("pk", flat=True)
            ),
            grants,
        )
        self.assertEqual(current.get_model("contenttypes", "ContentType").objects.get(pk=ct.pk).app_label, "registry")
        self.assertEqual(
            current.get_model("playtests", "PlaytestRun").objects.get(pk=run.pk).last_received_at, receipt.received_at
        )
        self.assertTrue(current.get_model("playtests", "PlaytestRound").objects.get(pk=round_.pk).comments_enabled)
        self.assertFalse(
            current.get_model("playtests", "PlaytestRound").objects.get(pk=round_.pk).require_browser_origin
        )
        self.assert_legacy_comments_converted(current, run, project, plain, contact, legacy_batch["comment"])
        self.assertFalse(any(table.startswith("alumni_") for table in connection.introspection.table_names()))
        # A live legacy client extends its old run: two events deduplicate, three arrive.
        healthy_purge()
        response = self.post(batch)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["accepted_events"], 3)
        self.assertEqual(current.get_model("playtests", "PlaytestEvent").objects.filter(run_id=run.pk).count(), 5)
        upgraded_run = current.get_model("playtests", "PlaytestRun").objects.get(pk=run.pk)
        self.assertEqual(upgraded_run.expires_at, run.expires_at)
        self.assertNotEqual(upgraded_run.summary_version, "legacy")
        # A retry of the legacy batch still gets its original receipt.
        response = self.post(legacy_batch)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["receipt_id"], str(receipt.pk))
        # The unchanged comment re-sent under a new batch_id is a duplicate, not a 409 conflict.
        response = self.post({**legacy_batch, "batch_id": str(uuid.uuid4())})
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual((response.json()["accepted_events"], response.json()["accepted_comment"]), (0, False))
        # Purge accounting matches the converted rows exactly.
        from .retention import reconcile

        report = reconcile(project.pk)
        self.assertEqual(report["before"], report["expected"])

    def post(self, body):
        return self.client.post("/api/playtests/v1/batches/", compact(body), content_type="application/json")

    def assert_legacy_comments_converted(self, current, run, project, plain, contact, wire):
        Comment = current.get_model("playtests", "PlaytestComment")
        upgraded = Comment.objects.get(pk=contact.pk)
        self.assertEqual(upgraded.text, "Write me at [redacted], thanks")
        self.assertTrue(upgraded.redacted)
        self.assertEqual(upgraded.content_hash, digest(wire))
        kept = Comment.objects.get(pk=plain.pk)
        self.assertEqual((kept.text, kept.redacted), (plain.text, False))
        self.assertEqual(kept.content_hash, digest({"comment_id": str(plain.client_id), "text": plain.text}))
        budget = current.get_model("playtests", "PlaytestBudget").objects.get(project_id=project.pk)
        shrink = len(canonical(wire)) - len(canonical({**wire, "text": upgraded.text}))
        self.assertGreater(shrink, 0)
        self.assertEqual(budget.daily_bytes - budget.retained_bytes, shrink)
        self.assertEqual(budget.retained_events, 2)
        self.assertEqual(
            current.get_model("playtests", "PlaytestRun").objects.get(pk=run.pk).expires_at, run.expires_at
        )


class Migration0006SelfContainedTests(SimpleTestCase):
    """Ensure migration 0006 imports no live app modules and stays in parity with live helpers."""

    def test_migration_0006_has_no_live_app_imports(self):
        path = Path(__file__).resolve().parent / "migrations" / "0006_redact_legacy_comments.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith(("apps.", "config.")), alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertFalse(node.module.startswith(("apps.", "config.")), node.module)

    def test_migration_0006_helpers_match_live_contract_helpers(self):
        mig = importlib.import_module("apps.playtests.migrations.0006_redact_legacy_comments")
        self.assertEqual(mig.MAX_COMMENT_CHARACTERS, LIMITS["max_comment_characters"])
        samples = [
            "Plain comment with UTF-8: café 日本語",
            "Reach me at player@example.invalid or https://example.com/path",
            "Call +1 (555) 123-4567 or www.example.org",
            "UUID 11111111-2222-4333-8444-555555555555 inside text",
            "x" * 1050,
            "a@b.co " * 200,
        ]
        for text in samples:
            with self.subTest(sample=text[:40]):
                self.assertEqual(mig._redact(text), live_redact(text))
                payload = {"comment_id": "11111111-2222-4333-8444-555555555555", "text": text, "n": 1.0}
                self.assertEqual(mig._canonical(payload), canonical(payload))
                self.assertEqual(mig._digest(payload), digest(payload))
