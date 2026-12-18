"""Local-operator cohort provisioning. One-time passwords go once to a new mode-0600 file."""

import csv
from dataclasses import dataclass
import json
import os
from pathlib import Path
import secrets
from typing import Any

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.db import transaction

from apps.playtests.configuration import create_game
from apps.playtests.models import PlaytestMembership, PlaytestProject
from apps.registry.models import Project, Studio
from apps.registry.validators import prohibit_controls

VALID_ROLES = frozenset(PlaytestMembership.Role.values)
JSON_TEAM_KEYS = frozenset({"title", "studio", "members"})
JSON_MEMBER_KEYS = frozenset({"username", "role", "email"})
CSV_REQUIRED_COLUMNS = frozenset({"title", "username", "role"})
CSV_ALLOWED_COLUMNS = frozenset({"title", "studio", "username", "role", "email"})
MAX_TITLE_LENGTH = 160
MAX_EMAIL_LENGTH = 254


class CohortError(ValueError):
    """Safe validation or conflict error raised before/during cohort provisioning."""


@dataclass(frozen=True)
class MemberSpec:
    username: str
    role: str
    email: str = ""


@dataclass(frozen=True)
class TeamSpec:
    title: str
    studio: str
    members: tuple[MemberSpec, ...]

    @property
    def effective_studio(self) -> str:
        return self.studio or self.title


def _clean_text(value: Any, *, field: str, required: bool, context: str) -> str:
    if value is None:
        if required:
            raise CohortError(f"{context}: {field} is required.")
        return ""
    if not isinstance(value, str):
        raise CohortError(f"{context}: {field} must be a string.")
    cleaned = value.strip()
    if required and not cleaned:
        raise CohortError(f"{context}: {field} must not be empty.")
    return cleaned


def _validate_title_or_studio(value: str, *, field: str, context: str) -> None:
    if len(value) > MAX_TITLE_LENGTH:
        raise CohortError(f"{context}: {field} exceeds {MAX_TITLE_LENGTH} characters.")
    try:
        prohibit_controls(value)
    except ValidationError as exc:
        raise CohortError(f"{context}: {field} contains invalid control characters.") from exc


def _validate_member(username: str, role: str, email: str, *, context: str) -> MemberSpec:
    user_model = get_user_model()
    username_field = user_model._meta.get_field("username")
    if any(char.isspace() for char in username):
        raise CohortError(f"{context}: username must not contain whitespace.")
    try:
        username_field.run_validators(username)
    except ValidationError as exc:
        raise CohortError(f"{context}: invalid username {username!r}.") from exc
    if getattr(username_field, "max_length", None) and len(username) > username_field.max_length:
        raise CohortError(f"{context}: username {username!r} is too long.")
    if role not in VALID_ROLES:
        allowed = ", ".join(sorted(VALID_ROLES))
        raise CohortError(f"{context}: role {role!r} must be one of {allowed}.")
    if email:
        if len(email) > MAX_EMAIL_LENGTH:
            raise CohortError(f"{context}: email exceeds {MAX_EMAIL_LENGTH} characters.")
        try:
            prohibit_controls(email)
            validate_email(email)
        except ValidationError as exc:
            raise CohortError(f"{context}: invalid email address.") from exc
    return MemberSpec(username=username, role=role, email=email)


def _parse_json_cohort(raw_text: str) -> list[TeamSpec]:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise CohortError(f"Invalid JSON input: {exc.msg} (line {exc.lineno}).") from exc
    if isinstance(data, dict):
        unknown = sorted(set(data) - {"teams"})
        if unknown:
            raise CohortError(f"Unknown top-level key(s): {', '.join(unknown)}.")
        teams_raw = data.get("teams")
    elif isinstance(data, list):
        teams_raw = data
    else:
        raise CohortError("JSON root must be an object with 'teams' or a list of teams.")
    if not isinstance(teams_raw, list) or not teams_raw:
        raise CohortError("Cohort must contain a non-empty 'teams' list.")

    teams: list[TeamSpec] = []
    seen_titles: set[str] = set()
    for index, entry in enumerate(teams_raw, start=1):
        ctx = f"team[{index}]"
        if not isinstance(entry, dict):
            raise CohortError(f"{ctx}: must be an object.")
        unknown = sorted(set(entry) - JSON_TEAM_KEYS)
        if unknown:
            raise CohortError(f"{ctx}: unknown key(s): {', '.join(unknown)}.")
        title = _clean_text(entry.get("title"), field="title", required=True, context=ctx)
        _validate_title_or_studio(title, field="title", context=ctx)
        if title in seen_titles:
            raise CohortError(f"{ctx}: duplicate team title {title!r}.")
        seen_titles.add(title)
        studio = _clean_text(entry.get("studio"), field="studio", required=False, context=ctx)
        if studio:
            _validate_title_or_studio(studio, field="studio", context=ctx)
        members_raw = entry.get("members")
        if not isinstance(members_raw, list) or not members_raw:
            raise CohortError(f"{ctx}: 'members' must be a non-empty list.")
        members: list[MemberSpec] = []
        seen_members: set[str] = set()
        for member_index, member_entry in enumerate(members_raw, start=1):
            mctx = f"{ctx}.members[{member_index}]"
            if not isinstance(member_entry, dict):
                raise CohortError(f"{mctx}: must be an object.")
            unknown_member = sorted(set(member_entry) - JSON_MEMBER_KEYS)
            if unknown_member:
                raise CohortError(f"{mctx}: unknown key(s): {', '.join(unknown_member)}.")
            username = _clean_text(member_entry.get("username"), field="username", required=True, context=mctx)
            role = _clean_text(member_entry.get("role"), field="role", required=True, context=mctx)
            email = _clean_text(member_entry.get("email"), field="email", required=False, context=mctx)
            member = _validate_member(username, role, email, context=mctx)
            if member.username in seen_members:
                raise CohortError(f"{mctx}: duplicate username {member.username!r} in team {title!r}.")
            seen_members.add(member.username)
            members.append(member)
        teams.append(TeamSpec(title=title, studio=studio, members=tuple(members)))
    return teams


def _parse_csv_cohort(raw_text: str) -> list[TeamSpec]:
    reader = csv.DictReader(raw_text.splitlines())
    if not reader.fieldnames:
        raise CohortError("CSV file is missing a header row.")
    header = [name.strip() for name in reader.fieldnames]
    if len(set(header)) != len(header):
        raise CohortError("CSV header contains duplicate column names.")
    header_set = set(header)
    missing = sorted(CSV_REQUIRED_COLUMNS - header_set)
    if missing:
        raise CohortError(f"CSV header is missing required column(s): {', '.join(missing)}.")
    unknown = sorted(header_set - CSV_ALLOWED_COLUMNS)
    if unknown:
        raise CohortError(f"CSV header contains unknown column(s): {', '.join(unknown)}.")
    reader.fieldnames = header

    grouped: dict[str, tuple[str, list[MemberSpec], set[str]]] = {}
    for row_number, row in enumerate(reader, start=2):
        if None in row:
            raise CohortError(f"row {row_number}: unexpected extra column(s).")
        if all(not (value or "").strip() for value in row.values()):
            continue
        ctx = f"row {row_number}"
        title = _clean_text(row.get("title"), field="title", required=True, context=ctx)
        _validate_title_or_studio(title, field="title", context=ctx)
        studio = _clean_text(row.get("studio"), field="studio", required=False, context=ctx)
        if studio:
            _validate_title_or_studio(studio, field="studio", context=ctx)
        username = _clean_text(row.get("username"), field="username", required=True, context=ctx)
        role = _clean_text(row.get("role"), field="role", required=True, context=ctx)
        email = _clean_text(row.get("email"), field="email", required=False, context=ctx)
        member = _validate_member(username, role, email, context=ctx)

        if title not in grouped:
            grouped[title] = (studio, [], set())
        group_studio, members, seen_members = grouped[title]
        if group_studio != studio:
            raise CohortError(f"{ctx}: inconsistent studio for team {title!r}.")
        if member.username in seen_members:
            raise CohortError(f"{ctx}: duplicate username {member.username!r} in team {title!r}.")
        seen_members.add(member.username)
        members.append(member)

    if not grouped:
        raise CohortError("CSV file contains no team rows.")
    return [
        TeamSpec(title=title, studio=studio, members=tuple(members)) for title, (studio, members, _) in grouped.items()
    ]


def load_cohort(path: Path) -> list[TeamSpec]:
    suffix = path.suffix.lower()
    if suffix not in {".json", ".csv"}:
        raise CohortError("Unsupported input format; use a .json or .csv file.")
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise CohortError(f"Could not read input file: {type(exc).__name__}.") from exc
    teams = _parse_json_cohort(raw_text) if suffix == ".json" else _parse_csv_cohort(raw_text)

    # Validate cross-team email consistency for shared usernames.
    user_emails: dict[str, str] = {}
    for team in teams:
        for member in team.members:
            if not member.email:
                continue
            previous = user_emails.get(member.username)
            if previous and previous != member.email:
                raise CohortError(f"Conflicting email addresses for username {member.username!r}.")
            user_emails[member.username] = member.email
    return teams


def _resolve_existing_project(team: TeamSpec) -> PlaytestProject | None:
    matches = list(PlaytestProject.objects.select_related("project__studio").filter(project__title=team.title))
    if len(matches) > 1 and team.studio:
        matches = [item for item in matches if item.project.studio.name == team.studio]
    if len(matches) > 1:
        raise CohortError(f"Ambiguous game title: {team.title!r} matches multiple projects.")
    if len(matches) == 1:
        existing = matches[0]
        if team.studio and existing.project.studio.name != team.studio:
            raise CohortError(f"Game {team.title!r} already exists under studio {existing.project.studio.name!r}.")
        return existing
    return None


def _resolve_existing_studio(name: str, created_studios: dict[str, Studio]) -> Studio | None:
    if name in created_studios:
        return created_studios[name]
    matches = list(Studio.objects.filter(name=name))
    if len(matches) > 1:
        raise CohortError(f"Ambiguous studio name: {name!r} matches multiple studios.")
    return matches[0] if matches else None


def _collect_user_emails(teams: list[TeamSpec]) -> dict[str, str]:
    emails: dict[str, str] = {}
    for team in teams:
        for member in team.members:
            if member.email:
                emails[member.username] = member.email
    return emails


def _provision_cohort(
    teams: list[TeamSpec], *, dry_run: bool, reuse_existing: bool = False
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    user_model = get_user_model()
    user_emails = _collect_user_emails(teams)
    created_studios: dict[str, Studio] = {}
    planned_studios: set[str] = set()
    created_users: dict[str, Any] = {}
    planned_users: set[str] = set()
    existing_users_seen: set[str] = set()
    credential_entries: dict[str, dict[str, Any]] = {}

    team_summaries: list[dict[str, Any]] = []
    counts = {
        "teams_created": 0,
        "teams_reused": 0,
        "users_created": 0,
        "users_existing": 0,
        "memberships_created": 0,
        "memberships_updated": 0,
        "memberships_unchanged": 0,
    }

    for team in teams:
        project = _resolve_existing_project(team)
        if project is not None and not reuse_existing:
            # Two cohorts can pick the same title; never grant one team access to another team's data by accident.
            raise CohortError(f"Game {team.title!r} already exists. Pass --reuse-existing to add these members to it.")
        if project is not None:
            team_action = "reused"
            studio_action = "reused"
            studio_name = project.project.studio.name
            counts["teams_reused"] += 1
        else:
            studio_name = team.effective_studio
            existing_studio = _resolve_existing_studio(studio_name, created_studios)
            if existing_studio is not None or studio_name in planned_studios:
                studio_action = "reused"
            else:
                studio_action = "created"
            if dry_run:
                probe_studio = existing_studio or Studio(name=studio_name, slug="studio-dryrun")
                if existing_studio is None:
                    probe_studio.full_clean()
                    planned_studios.add(studio_name)
                Project(studio=probe_studio, title=team.title, slug="game-dryrun").full_clean(exclude=["studio"])
            else:
                if existing_studio is not None:
                    project = create_game(team.title, studio=existing_studio)
                else:
                    project = create_game(team.title, studio_name=studio_name)
                    created_studios[studio_name] = project.project.studio
            team_action = "created"
            counts["teams_created"] += 1

        member_summaries: list[dict[str, Any]] = []
        for member in team.members:
            user = created_users.get(member.username)
            if user is not None or member.username in planned_users:
                user_action = "created"
            else:
                user = user_model.objects.filter(username=member.username).first()
                if user is not None and not reuse_existing:
                    raise CohortError(
                        f"Account {member.username!r} already exists. Pass --reuse-existing to grant it access."
                    )
                if user is not None:
                    user_action = "existing"
                    if member.username not in existing_users_seen:
                        existing_users_seen.add(member.username)
                        counts["users_existing"] += 1
                else:
                    user_action = "created"
                    email = user_emails.get(member.username, "")
                    if dry_run:
                        probe_user = user_model(
                            username=member.username,
                            email=email,
                            is_active=True,
                            is_staff=False,
                            is_superuser=False,
                        )
                        probe_user.full_clean(exclude=["password"])
                        planned_users.add(member.username)
                    else:
                        password = secrets.token_urlsafe(18)
                        user = user_model(
                            username=member.username,
                            email=email,
                            is_active=True,
                            is_staff=False,
                            is_superuser=False,
                        )
                        user.set_password(password)
                        user.full_clean()
                        user.save()
                        created_users[member.username] = user
                        credential_entries[member.username] = {
                            "username": member.username,
                            "password": password,
                            "teams": [],
                        }
                    counts["users_created"] += 1

            if member.username in credential_entries:
                credential_entries[member.username]["teams"].append({"title": team.title, "role": member.role})

            if project is not None and user is not None:
                membership = PlaytestMembership.objects.filter(project=project, user=user).first()
            else:
                membership = None

            if membership is None:
                membership_action = "created"
                if not dry_run:
                    assert project is not None and user is not None
                    created_membership = PlaytestMembership(
                        project=project,
                        user=user,
                        role=member.role,
                        is_active=True,
                    )
                    created_membership.full_clean()
                    created_membership.save()
                counts["memberships_created"] += 1
            elif membership.role != member.role or not membership.is_active:
                membership_action = "updated"
                if not dry_run:
                    membership.role = member.role
                    membership.is_active = True
                    membership.full_clean()
                    membership.save(update_fields=["role", "is_active", "updated_at"])
                counts["memberships_updated"] += 1
            else:
                membership_action = "unchanged"
                counts["memberships_unchanged"] += 1

            member_summaries.append(
                {
                    "username": member.username,
                    "role": member.role,
                    "user_action": user_action,
                    "membership_action": membership_action,
                }
            )

        team_summaries.append(
            {
                "title": team.title,
                "studio": studio_name,
                "project_id": str(project.pk) if project is not None else None,
                "action": team_action,
                "studio_action": studio_action,
                "members": member_summaries,
            }
        )

    credentials = list(credential_entries.values())
    summary = {
        "ok": True,
        "dry_run": dry_run,
        "teams": team_summaries,
        "counts": counts,
        "credentials_written": 0 if dry_run else len(credentials),
    }
    return summary, credentials


class Command(BaseCommand):
    help = (
        "Provision teams (studios, games, accounts, and project memberships) from a JSON or CSV cohort file. "
        "Writes generated one-time passwords once to a new mode-0600 file, never to stdout or logs."
    )

    def add_arguments(self, parser):
        parser.add_argument("--input", dest="input_path", required=True, help="Path to a .json or .csv cohort file.")
        parser.add_argument(
            "--output",
            dest="output_path",
            help="Path to a new mode-0600 JSON file for generated one-time passwords (required unless --dry-run).",
        )
        parser.add_argument(
            "--reuse-existing",
            action="store_true",
            help="Allow adding members to games and accounts that already exist (re-runs and role changes).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate input and print the provisioning plan without modifying the database or writing files.",
        )

    def handle(self, *args, **options):
        dry_run = bool(options["dry_run"])
        output_path = options.get("output_path")
        if not dry_run and not output_path:
            raise CommandError("Specify --output for a new credentials file, or pass --dry-run.")

        try:
            teams = load_cohort(Path(options["input_path"]))
        except CohortError as exc:
            raise CommandError(str(exc)) from None

        if dry_run:
            try:
                summary, _ = _provision_cohort(teams, dry_run=True, reuse_existing=options["reuse_existing"])
            except (CohortError, ValidationError) as exc:
                raise CommandError(str(exc)) from None
            self.stdout.write(json.dumps(summary, indent=2))
            return

        assert isinstance(output_path, str)
        # Reserve the output path before committing any accounts or projects.
        try:
            descriptor = os.open(output_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except OSError as exc:
            raise CommandError("credential_output_unavailable: choose a new writable path") from exc

        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream, transaction.atomic():
                summary, credentials = _provision_cohort(teams, dry_run=False, reuse_existing=options["reuse_existing"])
                stream.write(json.dumps({"credentials": credentials}, indent=2) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        except Exception as exc:
            Path(output_path).unlink(missing_ok=True)
            if isinstance(exc, CohortError):
                raise CommandError(str(exc)) from None
            raise CommandError(f"cohort_provisioning_failed: {type(exc).__name__}") from None

        self.stdout.write(json.dumps(summary, indent=2))
