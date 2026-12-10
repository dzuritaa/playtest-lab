"""Upgrade the published v0.9.0-beta schema with populated historical models."""

from datetime import timedelta
import json
import uuid

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from .contract import ROOT, compact
from .ingestion import canonical, digest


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
        model("PlaytestComment").objects.create(run=run, client_id=uuid.uuid4(), text="Players explored the map.")
        receipt = model("PlaytestReceipt").objects.create(
            project=project,
            run=run,
            batch_id=uuid.uuid4(),
            content_hash="a" * 64,
            accepted_events=2,
            received_at=now - timedelta(hours=1),
        )
        model("PlaytestBudget").objects.create(
            project=project,
            quota_day=now.date(),
            daily_events=2,
            retained_events=2,
            daily_bytes=size + 256,
            retained_bytes=size + 256,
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
            ("registry", name, list(old.get_model("alumni", name).objects.values())) for name in ("Studio", "Project")
        ]
        snapshots.extend(("playtests", name, list(model(name).objects.values())) for name in names)
        members = list(studio.members.values_list("pk", flat=True))
        grants = list(user.user_permissions.values_list("pk", flat=True))

        current = self.migrate_head()
        for app, name, rows in snapshots:
            upgraded = current.get_model(app, name)
            for row in rows:
                with self.subTest(model=name, pk=row["id"]):
                    self.assertEqual(upgraded.objects.filter(pk=row["id"]).values(*row).get(), row)
        self.assertEqual(
            list(
                current.get_model("registry", "Studio").objects.get(pk=studio.pk).members.values_list("pk", flat=True)
            ),
            members,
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
        self.assertEqual(current.get_model("playtests", "PlaytestComment").objects.get(run_id=run.pk).content_hash, "")
        self.assertFalse(any(table.startswith("alumni_") for table in connection.introspection.table_names()))
        # A live legacy client extends its old run: two events deduplicate, three arrive.
        response = self.client.post("/api/playtests/v1/batches/", compact(batch), content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["accepted_events"], 3)
        self.assertEqual(current.get_model("playtests", "PlaytestEvent").objects.filter(run_id=run.pk).count(), 5)
        upgraded_run = current.get_model("playtests", "PlaytestRun").objects.get(pk=run.pk)
        self.assertEqual(upgraded_run.expires_at, run.expires_at)
        self.assertNotEqual(upgraded_run.summary_version, "legacy")
