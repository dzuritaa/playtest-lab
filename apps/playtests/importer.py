"""Import Playtest Lab configuration (and optionally unexpired runs) exported from gtc-web.

The input is the JSON written by a read-only ``manage.py dumpdata`` on gtc-web; see
docs/upgrading-from-gtc-web.md. Public identifiers baked into shipped builds are kept:
PlaytestProject, build and round primary keys, and every round's ``collection_id``.
Runs keep their client identifiers, receipts and original expiry (never extended).

Imported events and comments pass the same contract checks as ingestion
(``ingestion.load_batch`` on one-event batches rebuilt from the export, then the
round identity/ruleset check), are hashed and stored by ``ingestion.event_row``,
and every run is replayed with the shared stream validator. Any rejection rolls
the whole import back.
"""

from collections import Counter, defaultdict
import json
from typing import Any
import uuid

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext as _

from apps.registry.models import Project, Studio

from .adapters import ADAPTERS
from .contract_limits import LIMITS, compact
from .errors import ContractViolation, IngestionError
from .ingestion import check_identity, event_row, load_batch, redacted_comment
from .models import (
    PlaytestBudget,
    PlaytestBuild,
    PlaytestComment,
    PlaytestEvent,
    PlaytestProject,
    PlaytestReceipt,
    PlaytestRound,
    PlaytestRun,
    PlaytestSession,
    PlaytestTester,
)
from .policy import limits
from .replay import digest, replay_run
from .retention import charges

CONFIG_MODELS = (
    "alumni.studio",
    "alumni.project",
    "playtests.playtestproject",
    "playtests.playtestbuild",
    "playtests.playtestround",
)
RUN_MODELS = (
    "playtests.playtesttester",
    "playtests.playtestrun",
    "playtests.playtestsession",
    "playtests.playtestevent",
    "playtests.playtestcomment",
    "playtests.playtestreceipt",
)


class Rejected(Exception):
    """The export cannot be imported; nothing is written."""


class DryRun(Exception):
    pass


def when(value):
    if value is None:
        return None
    parsed = parse_datetime(value) if isinstance(value, str) else None
    if parsed is None or timezone.is_naive(parsed):
        raise Rejected(_("Invalid or naive datetime in export: %(value)r") % {"value": value})
    return parsed


def as_uuid(value):
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise Rejected(_("Invalid UUID in export: %(value)r") % {"value": value}) from None


def field(record, name):
    try:
        return record["fields"][name]
    except (KeyError, TypeError):
        raise Rejected(
            _("%(model)s %(pk)s has no field %(field)s.")
            % {"model": record.get("model"), "pk": record.get("pk"), "field": name}
        ) from None


def read_export(path):
    try:
        with open(path, encoding="utf-8") as handle:
            records = json.load(handle)
    except (OSError, ValueError) as exc:
        raise Rejected(_("Cannot read export %(path)s: %(error)s") % {"path": path, "error": exc}) from None
    if not isinstance(records, list) or not all(isinstance(r, dict) and "model" in r for r in records):
        raise Rejected(_("The export must be the JSON list written by manage.py dumpdata."))
    grouped = defaultdict(list)
    for record in records:
        grouped[str(record["model"]).lower()].append(record)
    return grouped


class Importer:
    def __init__(self, grouped, *, include_runs, now):
        self.grouped = grouped
        self.include_runs = include_runs
        self.now = now
        self.report: dict[str, Counter[str]] = {
            "created": Counter(),
            "unchanged": Counter(),
            "skipped": Counter(),
            "ignored": Counter(),
        }
        known = CONFIG_MODELS + (RUN_MODELS if include_runs else ())
        for model, records in grouped.items():
            if model not in known:
                self.report["ignored"][model] += len(records)

    def same(self, label, pk, existing, expected):
        changed = sorted(name for name, value in expected.items() if existing[name] != value)
        if changed:
            raise Rejected(
                _("%(model)s %(pk)s already exists with different %(fields)s; nothing was imported.")
                % {"model": label, "pk": pk, "fields": ", ".join(changed)}
            )
        self.report["unchanged"][label] += 1

    def created(self, label):
        self.report["created"][label] += 1

    def run(self):
        projects = self.import_config()
        if self.include_runs:
            for project in projects:
                self.import_runs(project)
        return self.report

    # Configuration ---------------------------------------------------------------------

    def import_config(self):
        studios = {r["pk"]: r for r in self.grouped["alumni.studio"]}
        games = {r["pk"]: r for r in self.grouped["alumni.project"]}
        labs = {}
        for record in self.grouped["playtests.playtestproject"]:
            game = games.get(field(record, "project"))
            if game is None:
                raise Rejected(_("Playtest project %(pk)s references a missing alumni project.") % {"pk": record["pk"]})
            studio = studios.get(field(game, "studio"))
            if studio is None:
                raise Rejected(_("Alumni project %(pk)s references a missing studio.") % {"pk": game["pk"]})
            labs[record["pk"]] = self.lab(record, self.registry_project(studio, game))
        builds = {}
        for record in self.grouped["playtests.playtestbuild"]:
            lab = labs.get(field(record, "project"))
            if lab is None:
                raise Rejected(_("Build %(pk)s references a missing playtest project.") % {"pk": record["pk"]})
            builds[record["pk"]] = self.build(record, lab)
        self.rounds = {}
        for record in self.grouped["playtests.playtestround"]:
            build = builds.get(field(record, "build"))
            if build is None:
                raise Rejected(_("Round %(pk)s references a missing build.") % {"pk": record["pk"]})
            self.rounds[record["pk"]] = self.round(record, build)
        return list(labs.values())

    def registry_project(self, studio_record, game_record):
        slug, name = field(studio_record, "slug"), field(studio_record, "name")
        studio = Studio.objects.filter(slug=slug).first()
        if studio is None:
            studio = Studio.objects.create(slug=slug, name=name)
            self.created("registry.studio")
        else:
            self.same("registry.studio", slug, {"name": studio.name}, {"name": name})
        slug, title = field(game_record, "slug"), field(game_record, "title")
        game = Project.objects.filter(studio=studio, slug=slug).first()
        if game is None:
            game = Project.objects.create(studio=studio, slug=slug, title=title)
            self.created("registry.project")
        else:
            self.same("registry.project", slug, {"title": game.title}, {"title": title})
        return game

    def lab(self, record, game):
        pk = as_uuid(record["pk"])
        lab = PlaytestProject.objects.filter(pk=pk).first()
        if lab is not None:
            self.same("playtests.playtestproject", pk, {"project_id": lab.project_id}, {"project_id": game.pk})
            return lab
        lab = PlaytestProject(
            pk=pk,
            project=game,
            is_enabled=bool(field(record, "is_enabled")),
            is_archived=bool(field(record, "is_archived")),
        )
        self.save(lab, "playtests.playtestproject")
        return lab

    def build(self, record, lab):
        pk = as_uuid(record["pk"])
        adapter, ruleset = field(record, "adapter"), field(record, "ruleset")
        if adapter not in ADAPTERS:
            raise Rejected(_("Build %(pk)s uses unknown adapter %(adapter)r.") % {"pk": pk, "adapter": adapter})
        if ruleset not in ADAPTERS[adapter].rulesets:
            raise Rejected(
                _("Build %(pk)s: ruleset %(ruleset)r is not registered for %(adapter)s.")
                % {"pk": pk, "ruleset": ruleset, "adapter": adapter}
            )
        identity = {
            "project_id": lab.pk,
            "source_revision": field(record, "source_revision"),
            "adapter": adapter,
            "ruleset": ruleset,
            "telemetry_definition": record["fields"].get("telemetry_definition", {}),
        }
        build = PlaytestBuild.objects.filter(pk=pk).first()
        if build is not None:
            self.same("playtests.playtestbuild", pk, vars(build), identity)
            return build
        build = PlaytestBuild(
            pk=pk,
            project=lab,
            label=field(record, "label"),
            source_revision=identity["source_revision"],
            adapter=adapter,
            ruleset=ruleset,
            release_notes=record["fields"].get("release_notes", ""),
            telemetry_definition=identity["telemetry_definition"],
        )
        self.save(build, "playtests.playtestbuild")
        return build

    def round(self, record, build):
        pk = as_uuid(record["pk"])
        identity = {
            "build_id": build.pk,
            "collection_id": as_uuid(field(record, "collection_id")),
            "question": field(record, "question"),
            "player_profile": record["fields"].get("player_profile", ""),
            "browser_origin": record["fields"].get("browser_origin", ""),
            "is_test": record["fields"].get("is_test", False),
            "opened_at": when(field(record, "opened_at")),
            "closes_at": when(field(record, "closes_at")),
        }
        round_ = PlaytestRound.objects.filter(pk=pk).first()
        if round_ is not None:
            self.same("playtests.playtestround", pk, vars(round_), identity)
            return round_
        if PlaytestRound.objects.filter(collection_id=identity["collection_id"]).exists():
            raise Rejected(_("Round %(pk)s: its collection_id belongs to another round.") % {"pk": pk})
        round_ = PlaytestRound(
            pk=pk,
            build=build,
            label=field(record, "label"),
            closed_at=when(record["fields"].get("closed_at")),
            collection_revoked_at=when(record["fields"].get("collection_revoked_at")),
            comments_enabled=record["fields"].get("comments_enabled", True),
            # Imported rounds never collect until an operator unpauses them here.
            collection_paused=True,
            **{key: value for key, value in identity.items() if key != "build_id"},
        )
        self.save(round_, "playtests.playtestround")
        return round_

    def save(self, instance, label):
        try:
            instance.save(**({"importing": True} if isinstance(instance, PlaytestBuild) else {}))
        except ValidationError as exc:
            raise Rejected(
                _("%(model)s %(pk)s is not valid here: %(errors)s")
                % {"model": label, "pk": instance.pk, "errors": "; ".join(exc.messages)}
            ) from None
        self.created(label)

    # Runs ------------------------------------------------------------------------------

    def import_runs(self, lab):
        # Same lock as purge/reconcile: no batch of this project runs during the import.
        PlaytestProject.objects.select_for_update().get(pk=lab.pk)
        testers = {r["pk"]: r for r in self.grouped["playtests.playtesttester"]}
        children: dict[Any, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
        for model in ("playtestsession", "playtestevent", "playtestcomment", "playtestreceipt"):
            for record in self.grouped["playtests." + model]:
                children[field(record, "run")][model].append(record)
        imported = []
        for record in self.grouped["playtests.playtestrun"]:
            if str(field(record, "project")) != str(lab.pk):
                continue
            round_ = self.rounds.get(field(record, "round"))
            tester = testers.get(field(record, "tester"))
            if round_ is None or tester is None or field(tester, "round") != field(record, "round"):
                raise Rejected(_("Run %(pk)s references a missing round or tester.") % {"pk": record["pk"]})
            if when(field(record, "expires_at")) <= self.now:
                self.report["skipped"]["playtests.playtestrun (expired)"] += 1
                continue
            run = self.run_record(lab, round_, record, tester, children[record["pk"]])
            if run is not None:
                imported.append(run)
        if imported:
            # Retained accounting follows the data; daily admission counters are untouched.
            budget, _created = PlaytestBudget.objects.get_or_create(project=lab)
            added = charges(imported)
            budget.retained_events += added["events"]
            budget.retained_bytes += added["bytes"]
            budget.save(update_fields=["retained_events", "retained_bytes"])

    def validated(self, round_, record, tester_id, sessions, children):
        """Check every event and comment with ingestion's contract and identity checks.

        Each stored event is wrapped in a one-event batch with the run's real IDs and
        passed through ``load_batch``: the same bytes-level limits, strict JSON, adapter
        schema and event-local invariants as ``POST /batches/``. Returns the parsed
        events as (session client id, event, record) and the parsed comments.
        """
        envelope = {
            "schema_version": "1.0",
            "participation_version": "playtests-v1",
            "adapter": round_.build.adapter,
            "collection_id": str(round_.collection_id),
            "build_id": str(round_.build_id),
            "round_id": str(round_.pk),
            "tester_id": str(tester_id),
            "run_id": str(as_uuid(field(record, "client_id"))),
            "coverage": field(record, "coverage"),
        }

        def check(label, pk, session, events, comment=None):
            batch = {**envelope, "session_id": str(session), "batch_id": str(uuid.uuid4()), "events": events}
            if comment is not None:
                batch["comment"] = comment
            try:
                batch = load_batch(compact(batch), allow_retired=True)
                check_identity(round_, batch)
            except (ContractViolation, IngestionError, TypeError, ValueError) as exc:
                code = getattr(exc, "code", "schema_invalid")
                raise Rejected(
                    _("%(model)s %(pk)s fails the %(adapter)s contract (%(code)s).")
                    % {"model": label, "pk": pk, "adapter": round_.build.adapter, "code": code}
                ) from None
            return batch

        events = []
        for item in children["playtestevent"]:
            session = sessions.get(field(item, "session"))
            if session is None:
                raise Rejected(_("Event %(pk)s references a missing session.") % {"pk": item["pk"]})
            event = check("playtests.playtestevent", item["pk"], session, [field(item, "payload")])["events"][0]
            events.append((session, event, item))
        comments = []
        for item in children["playtestcomment"]:
            if not events:
                raise Rejected(_("Comment %(pk)s belongs to a run without events.") % {"pk": item["pk"]})
            wire = {"comment_id": str(as_uuid(field(item, "client_id"))), "text": field(item, "text")}
            session, first, _record = events[0]
            comments.append(check("playtests.playtestcomment", item["pk"], session, [first], wire)["comment"])
        return events, comments

    def run_record(self, lab, round_, record, tester_record, children):
        client_id = as_uuid(field(record, "client_id"))
        tester_id = as_uuid(field(tester_record, "client_id"))
        sessions = {r["pk"]: as_uuid(field(r, "client_id")) for r in children["playtestsession"]}
        events, comments = self.validated(round_, record, tester_id, sessions, children)
        rows = []
        for session, event, item in events:
            row = event_row(None, None, session, event)
            if (
                field(item, "content_hash") != row.content_hash
                or field(item, "size_bytes") != row.size_bytes
                or field(item, "client_id") != event["event_id"]
                or field(item, "sequence") != event["sequence"]
            ):
                raise Rejected(_("Event %(pk)s does not match its content hash.") % {"pk": item["pk"]})
            rows.append((session, row))
        receipts = {
            (as_uuid(r["pk"]), as_uuid(field(r, "batch_id")), field(r, "content_hash"))
            for r in children["playtestreceipt"]
        }
        existing = PlaytestRun.objects.filter(project=lab, client_id=client_id).select_related("tester").first()
        if existing is not None:
            stored = {
                "round_id": existing.round_id,
                "tester": existing.tester.client_id,
                "coverage": existing.coverage,
                "expires_at": existing.expires_at,
                "events": set(existing.events.values_list("client_id", "content_hash")),
                "receipts": set(existing.receipts.values_list("pk", "batch_id", "content_hash")),
            }
            self.same(
                "playtests.playtestrun",
                client_id,
                stored,
                {
                    "round_id": round_.pk,
                    "tester": tester_id,
                    "coverage": field(record, "coverage"),
                    "expires_at": when(field(record, "expires_at")),
                    "events": {(uuid.UUID(row.client_id), row.content_hash) for _session, row in rows},
                    "receipts": receipts,
                },
            )
            return None
        tester, _created = PlaytestTester.objects.get_or_create(round=round_, client_id=tester_id)
        run = PlaytestRun.objects.create(
            project=lab,
            round=round_,
            tester=tester,
            client_id=client_id,
            coverage=field(record, "coverage"),
            first_received_at=when(field(record, "first_received_at")),
            last_received_at=max(
                (when(field(item, "received_at")) for item in children["playtestreceipt"]),
                default=when(field(record, "first_received_at")),
            ),
            # Never extended: the original six-month limit from the first receipt on gtc-web.
            expires_at=when(field(record, "expires_at")),
        )
        local_sessions = {
            client: PlaytestSession.objects.create(run=run, client_id=client) for client in set(sessions.values())
        }
        for session, row in rows:
            row.run, row.session = run, local_sessions[session]
        PlaytestEvent.objects.bulk_create(row for _session, row in rows)
        configured = limits()
        for comment in comments:
            stored_comment, redacted = redacted_comment(comment, configured)
            PlaytestComment.objects.create(
                run=run,
                client_id=comment["comment_id"],
                text=stored_comment["text"],
                redacted=redacted,
                # The digest ingestion computes for this wire comment, so retries stay idempotent.
                content_hash=digest(comment),
            )
        for item in children["playtestreceipt"]:
            PlaytestReceipt.objects.create(
                pk=as_uuid(item["pk"]),
                project=lab,
                run=run,
                batch_id=as_uuid(field(item, "batch_id")),
                content_hash=field(item, "content_hash"),
                accepted_events=field(item, "accepted_events"),
                accepted_comment=field(item, "accepted_comment"),
                received_at=when(field(item, "received_at")),
                metadata_bytes=item["fields"].get("metadata_bytes", LIMITS["receipt_metadata_bytes"]),
            )
        adapter = ADAPTERS[round_.build.adapter]
        try:
            replay_run(run, adapter.name, [(str(session), event) for session, event, _item in events])
        except ContractViolation as exc:
            raise Rejected(
                _("Run %(pk)s fails %(adapter)s stream validation (%(code)s).")
                % {"pk": client_id, "adapter": adapter.name, "code": exc.code}
            ) from None
        for label, count in (
            ("playtests.playtestrun", 1),
            ("playtests.playtestsession", len(local_sessions)),
            ("playtests.playtestevent", len(rows)),
            ("playtests.playtestcomment", len(comments)),
            ("playtests.playtestreceipt", len(children["playtestreceipt"])),
        ):
            self.report["created"][label] += count
        return run


def import_export(path, *, apply=False, include_runs=False, now=None):
    """Read and import an export in one transaction; roll back unless ``apply``."""
    importer = Importer(read_export(path), include_runs=include_runs, now=now or timezone.now())
    try:
        with transaction.atomic():
            report = importer.run()
            if not apply:
                raise DryRun()
    except DryRun:
        pass
    result = {
        "mode": "apply" if apply else "dry_run",
        **{key: dict(sorted(value.items())) for key, value in report.items()},
    }
    if report["created"]["playtests.playtestround"]:
        result["note"] = _("Created rounds are paused. Unpause them here only at cutover.")
    return result
