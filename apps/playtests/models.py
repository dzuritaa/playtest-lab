"""Private configuration and durable, project-scoped telemetry records."""

from datetime import timedelta
import hashlib
import uuid

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import models, transaction
from django.db.models import F, Q
from django.db.models.functions import Now
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel

from .cloud.models import CloudStudio as CloudStudio
from .contract_limits import LIMITS
from .erasure_keys import tester_erasure_hash
from .invitations.models import PlaytestInvitation as PlaytestInvitation
from .origins import valid_origin
from .permissions import is_active_user, is_operator


class ValidatedConfiguration(TimeStampedModel):
    class Meta:
        abstract = True

    def previous_values(self, fields):
        if self._state.adding:
            return None
        old = type(self).objects.filter(pk=self.pk).values(*fields).first()
        if old is None:
            raise ValidationError(_("The identifier of this configuration cannot be changed."))
        return old

    def require_unchanged(self, old, fields):
        changed = [field for field in fields if old[field] != getattr(self, field)]
        if changed:
            raise ValidationError(_("The identity and context of this configuration cannot be changed."))

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class ProjectQuerySet(models.QuerySet):
    def visible_to(self, user):
        if not is_active_user(user):
            return self.none()
        if is_operator(user):
            return self.all()
        return self.filter(memberships__user=user, memberships__is_active=True)


class PlaytestProject(ValidatedConfiguration):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.OneToOneField(
        "registry.Project",
        on_delete=models.PROTECT,
        related_name="playtest_lab",
        verbose_name=_("game"),
    )
    allow_build_hosting = models.BooleanField(_("allow hosted ZIP downloads"), default=False)
    ingestion_limits = models.JSONField(
        _("ingestion policy overrides"),
        default=dict,
        blank=True,
        help_text=_("Optional JSON rate and budget overrides for this project; empty values use server policy."),
    )
    is_enabled = models.BooleanField(_("enabled"), default=False)
    is_archived = models.BooleanField(_("archived"), default=False)

    objects = ProjectQuerySet.as_manager()

    class Meta:
        verbose_name = _("Playtest Lab project")
        verbose_name_plural = _("Playtest Lab projects")
        ordering = ["project__title", "pk"]
        permissions = [("manage_playtests", _("Can manage Playtest Lab"))]
        constraints = [
            models.CheckConstraint(
                condition=~Q(is_enabled=True, is_archived=True),
                name="playtest_archive_disables_project",
            )
        ]

    def clean(self):
        super().clean()
        from .policy import limits

        try:
            limits(self)
        except ImproperlyConfigured as exc:
            raise ValidationError({"ingestion_limits": str(exc)}) from exc
        if self.is_enabled and self.is_archived:
            raise ValidationError({"is_enabled": _("Disable the project before archiving it.")})
        old = self.previous_values(["project_id"])
        if old:
            self.require_unchanged(old, ["project_id"])

    def save(self, *args, **kwargs):
        adding = self._state.adding
        result = super().save(*args, **kwargs)
        if adding:
            # Ingestion only updates this row; creating it here keeps that insert off the batch path.
            PlaytestBudget.objects.get_or_create(project=self)
        return result

    def __str__(self):
        return str(self.project)


class PlaytestAccessToken(models.Model):
    """High-entropy, hash-only credentials; never embedded in game configuration."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(PlaytestProject, on_delete=models.CASCADE, related_name="access_tokens")
    label = models.CharField(max_length=120)
    digest = models.CharField(max_length=64, unique=True, editable=False)
    issued_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE, editable=False)
    scope = models.CharField(
        max_length=16,
        choices=[
            ("read", "read"),
            ("configure", "configure"),
            ("read_configure", "read_configure"),
            ("editor", "editor"),
        ],
    )
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(scope__in=["read", "configure", "read_configure", "editor"]), name="playtest_access_scope"
            )
        ]

    def permits(self, scope):
        return (
            self.scope == "read_configure" or self.scope == scope or (scope == "editor" and self.scope == "configure")
        )


class PlaytestMembership(TimeStampedModel):
    class Role(models.TextChoices):
        READER = "reader", _("Reader")
        REVIEWER = "reviewer", _("Reviewer")
        MAINTAINER = "maintainer", _("Maintainer")

    project = models.ForeignKey(
        PlaytestProject, on_delete=models.CASCADE, related_name="memberships", verbose_name=_("project")
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="playtest_memberships",
        verbose_name=_("user account"),
    )
    role = models.CharField(_("role"), max_length=16, choices=Role.choices, default=Role.READER)
    is_active = models.BooleanField(_("active access"), default=True)

    class Meta:
        verbose_name = _("Playtest Lab membership")
        verbose_name_plural = _("Playtest Lab memberships")
        constraints = [
            models.UniqueConstraint(fields=["project", "user"], name="playtest_one_assignment_per_user"),
            models.CheckConstraint(
                condition=Q(role__in=["reader", "reviewer", "maintainer"]), name="playtest_valid_membership_role"
            ),
        ]
        indexes = [
            models.Index(fields=["user", "is_active", "project"], name="playtest_member_user_active"),
        ]

    def __str__(self):
        return _("Account %(user)s · %(project)s · %(role)s") % {
            "user": self.user_id,
            "project": self.project,
            "role": self.get_role_display(),
        }


class PlaytestBuild(ValidatedConfiguration):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        PlaytestProject, on_delete=models.PROTECT, related_name="builds", verbose_name=_("project")
    )
    label = models.CharField(_("build"), max_length=120)
    source_revision = models.CharField(_("commit or export identifier"), max_length=128)
    adapter = models.CharField(_("adapter"), max_length=40)
    ruleset = models.CharField(_("ruleset"), max_length=40)
    telemetry_definition = models.JSONField(_("telemetry definition"), default=dict, blank=True)
    # Editable after creation: notes describe the export, they do not identify it.
    release_notes = models.TextField(
        _("build changes"),
        max_length=4000,
        blank=True,
        help_text=_(
            "Version, date, what changed since the previous build and why. Shown to people reviewing its rounds."
        ),
    )

    class Meta:
        verbose_name = _("playtest build")
        verbose_name_plural = _("playtest builds")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["project", "-created_at"], name="playtest_build_proj_created"),
        ]

    def clean(self):
        super().clean()
        from .adapters import ADAPTERS

        if self.adapter not in ADAPTERS:
            raise ValidationError({"adapter": _("Unknown adapter.")})
        if self._state.adding and ADAPTERS[self.adapter].status != "active":
            raise ValidationError({"adapter": _("New builds require an active adapter.")})
        if self.ruleset not in ADAPTERS[self.adapter].rulesets:
            raise ValidationError({"ruleset": _("The ruleset does not match this game's adapter.")})
        if self.adapter == "standard-1":
            from playtest_lab.definitions import validate_definition

            try:
                validate_definition(self.telemetry_definition)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValidationError(
                    {"telemetry_definition": _("Invalid telemetry definition: %(error)s") % {"error": str(exc)}}
                ) from exc
        elif self.telemetry_definition:
            raise ValidationError({"telemetry_definition": _("Definitions require the standard adapter.")})
        fields = ["project_id", "source_revision", "adapter", "ruleset", "telemetry_definition"]
        old = self.previous_values(fields)
        if old:
            self.require_unchanged(old, fields)

    def __str__(self):
        return f"{self.label} · {self.project}"


class PlaytestRound(ValidatedConfiguration):
    MAX_OPEN_DAYS = LIMITS["max_round_open_days"]
    LATE_UPLOAD_DAYS = LIMITS["late_upload_days"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    build = models.ForeignKey(PlaytestBuild, on_delete=models.PROTECT, related_name="rounds", verbose_name=_("build"))
    collection_id = models.UUIDField(_("public collection identifier"), default=uuid.uuid4, unique=True, editable=False)
    label = models.CharField(_("round"), max_length=120)
    question = models.CharField(_("design question"), max_length=2000)
    player_profile = models.CharField(_("target player profile"), max_length=1000, blank=True)
    browser_origin = models.URLField(_("build HTTPS origin"), blank=True, max_length=200)
    opened_at = models.DateTimeField(_("opened at"), null=True, blank=True, editable=False)
    label_canonical = models.BinaryField(null=True, blank=True, editable=False)
    label_sha256 = models.CharField(max_length=64, blank=True, editable=False)
    closes_at = models.DateTimeField(_("scheduled close"), null=True, blank=True)
    closed_at = models.DateTimeField(_("early close"), null=True, blank=True, editable=False)
    require_browser_origin = models.BooleanField(_("require browser origin"), default=False)
    participant_limit = models.PositiveIntegerField(_("participant limit"), null=True, blank=True)
    comments_enabled = models.BooleanField(_("allow comments"), default=True)
    collection_paused = models.BooleanField(_("collection paused"), default=True)
    is_test = models.BooleanField(_("synthetic test round"), default=False)
    collection_revoked_at = models.DateTimeField(_("collection revoked at"), null=True, blank=True, editable=False)

    class Meta:
        verbose_name = _("playtest round")
        verbose_name_plural = _("playtest rounds")
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(opened_at=None) | (Q(closes_at__isnull=False) & Q(closes_at__gt=F("opened_at"))),
                name="playtest_round_closes_after_open",
            ),
            models.CheckConstraint(
                condition=Q(opened_at=None)
                | Q(closes_at__lte=F("opened_at") + timedelta(days=LIMITS["max_round_open_days"])),
                name="playtest_round_max_30_days",
            ),
            models.CheckConstraint(
                condition=Q(closed_at=None)
                | (
                    Q(opened_at__isnull=False)
                    & Q(closes_at__isnull=False)
                    & Q(closed_at__gte=F("opened_at"))
                    & Q(closed_at__lte=F("closes_at"))
                ),
                name="playtest_valid_early_close",
            ),
        ]
        indexes = [
            models.Index(fields=["build", "-created_at"], name="playtest_round_build_created"),
        ]

    def clean(self):
        super().clean()
        if self.require_browser_origin and not self.browser_origin:
            raise ValidationError({"browser_origin": _("Set an HTTPS origin when browser origin is required.")})
        if self.browser_origin and not valid_origin(self.browser_origin):
            raise ValidationError({"browser_origin": _("Use only the HTTPS origin, without a path or trailing slash.")})
        fields = [
            "build_id",
            "collection_id",
            "opened_at",
            "closes_at",
            "closed_at",
            "collection_revoked_at",
            "question",
            "player_profile",
            "browser_origin",
            "is_test",
            "comments_enabled",
            "participant_limit",
            "label_canonical",
            "label_sha256",
        ]
        old = self.previous_values(fields)
        if old:
            self.require_unchanged(old, ["build_id", "collection_id", "is_test"])
            if old["opened_at"] is not None:
                self.require_unchanged(
                    old,
                    [
                        "opened_at",
                        "closes_at",
                        "question",
                        "player_profile",
                        "browser_origin",
                        "comments_enabled",
                        "participant_limit",
                        "label_canonical",
                        "label_sha256",
                    ],
                )
            for field in ("closed_at", "collection_revoked_at"):
                if old[field] is not None:
                    self.require_unchanged(old, [field])
        if self.opened_at:
            if not self.closes_at or not self.opened_at < self.closes_at <= self.opened_at + timedelta(
                days=self.MAX_OPEN_DAYS
            ):
                raise ValidationError(
                    {"closes_at": _("The close must follow the opening and be within the next 30 days.")}
                )
        if self.closed_at and (
            not self.opened_at or not self.closes_at or not self.opened_at <= self.closed_at <= self.closes_at
        ):
            raise ValidationError(_("The early close must be within the round's window."))

    def save(self, *args, **kwargs):
        if (self._state.adding or not self.opened_at) and self.build_id:
            from .cloud.policy import participant_limit

            self.participant_limit = participant_limit(self)
        # Also cover historical imports and callers setting opened_at directly.
        if self.opened_at and self.build.adapter == "standard-1" and self.label_canonical is None:
            from playtest_lab.label import canonical_bytes

            from .configuration import round_label

            label = round_label(self)
            if not self.is_test and not label["operator"]["contact"]:
                raise ValidationError(
                    _(
                        "Set PLAYTESTS_OPERATOR_CONTACT to a public HTTPS or mailto URL for deletion requests before opening this round. Then download the updated client configuration."
                    ),
                    code="operator_contact_required",
                )
            self.label_canonical = canonical_bytes(label)
            self.label_sha256 = hashlib.sha256(self.label_canonical).hexdigest()
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = set(kwargs["update_fields"]) | {"label_canonical", "label_sha256"}
        return super().save(*args, **kwargs)

    @property
    def status(self):
        if self.opened_at is None:
            return "draft"
        if self.closed_at is not None or timezone.now() >= self.closes_at:
            return "closed"
        return "open"

    @property
    def label_status(self):
        if self.label_sha256:
            return "final"
        if "label_canonical" in self.get_deferred_fields():
            return "draft"
        return "final" if self.label_canonical is not None else "draft"

    @property
    def upload_deadline(self):
        end = self.closed_at or self.closes_at
        return end + timedelta(days=self.LATE_UPLOAD_DAYS) if self.opened_at and end else None

    @property
    def accepts_collection(self):
        from .collection import collection_error

        return collection_error(self) is None

    def open(self):
        with transaction.atomic():
            current = (
                type(self).objects.select_for_update(of=("self",)).select_related("build__project").get(pk=self.pk)
            )
            if current.opened_at is not None or current.collection_revoked_at is not None:
                raise ValidationError(
                    _("This round has already opened or been revoked. Create another round to continue.")
                )
            if not current.build.project.is_enabled or current.build.project.is_archived:
                raise ValidationError(_("Enable the project before opening the round."))
            current.opened_at = timezone.now()
            current.save()
        self.refresh_from_db()

    def close(self):
        with transaction.atomic():
            current = type(self).objects.select_for_update().get(pk=self.pk)
            if current.opened_at is None:
                raise ValidationError(_("The round is not open yet."))
            if current.closed_at is None:
                current.closed_at = min(timezone.now(), current.closes_at)
                current.save()
        self.refresh_from_db()

    def revoke(self):
        with transaction.atomic():
            current = type(self).objects.select_for_update().get(pk=self.pk)
            if current.collection_revoked_at is None:
                current.collection_revoked_at = timezone.now()
                current.collection_paused = True
                current.save()
        self.refresh_from_db()

    def __str__(self):
        return f"{self.label} · {self.build}"


class PlaytestTester(models.Model):
    round = models.ForeignKey(PlaytestRound, on_delete=models.PROTECT, related_name="testers")
    client_id = models.UUIDField()
    erasure_hash = models.CharField(max_length=64, editable=False)

    def save(self, *args, **kwargs):
        self.erasure_hash = tester_erasure_hash(self.round_id, self.client_id)
        return super().save(*args, **kwargs)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["round", "client_id"], name="playtest_tester_per_round")]
        indexes = [
            models.Index(fields=["client_id"], name="playtest_tester_client_id"),
            models.Index(fields=["round", "erasure_hash"], name="playtest_tester_erasure"),
        ]


class RunQuerySet(models.QuerySet):
    def visible_to(self, user):
        return self.filter(project__in=PlaytestProject.objects.visible_to(user), expires_at__gt=timezone.now())


class PlaytestRun(models.Model):
    project = models.ForeignKey(PlaytestProject, on_delete=models.PROTECT, related_name="runs")
    round = models.ForeignKey(PlaytestRound, on_delete=models.PROTECT, related_name="runs")
    tester = models.ForeignKey(PlaytestTester, on_delete=models.PROTECT, related_name="runs")
    client_id = models.UUIDField()
    coverage = models.CharField(max_length=16, choices=[("from_start", _("From start")), ("partial", _("Partial"))])
    first_received_at = models.DateTimeField(default=timezone.now)
    last_received_at = models.DateTimeField(default=timezone.now, db_default=Now())
    expires_at = models.DateTimeField(db_index=True)
    has_gaps = models.BooleanField(default=True)
    # Derived observations expire/delete with the run; never an independent archive.
    summary = models.JSONField(default=dict, db_default={}, editable=False)
    summary_version = models.CharField(max_length=40, blank=True, db_default="", editable=False)
    # Set when a rebuild fails permanently; scheduled rebuilds skip the run until a
    # successful rebuild or an explicit `rebuild_playtest_summaries --retry-failed`.
    rebuild_failed_at = models.DateTimeField(null=True, blank=True, editable=False)
    rebuild_error = models.CharField(max_length=64, blank=True, db_default="", editable=False)
    objects = RunQuerySet.as_manager()

    def clean(self):
        super().clean()
        if self.round_id and self.project_id != self.round.build.project_id:
            raise ValidationError({"project": _("Run and round must belong to the same project.")})
        if self.tester_id and self.tester.round_id != self.round_id:
            raise ValidationError({"tester": _("Tester and run must belong to the same round.")})

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "client_id"], name="playtest_run_per_project")]
        indexes = [
            models.Index(fields=["round", "first_received_at"], name="playtest_run_round_received"),
            models.Index(fields=["round", "expires_at"], name="playtest_run_round_expiry"),
            models.Index(fields=["project", "expires_at"], name="playtest_run_project_expiry"),
            models.Index(
                fields=["summary_version", "expires_at", "id"],
                condition=Q(rebuild_failed_at__isnull=True),
                name="playtest_run_summary_active",
            ),
            models.Index(
                fields=["summary_version", "expires_at", "id"],
                condition=Q(rebuild_failed_at__isnull=False),
                name="playtest_run_summary_failed",
            ),
            models.Index(fields=["round", "-last_received_at"], name="playtest_run_round_last_rec"),
        ]


class PlaytestRunState(models.Model):
    """Resumable validator and summary folds for incremental ingestion.

    Disposable derived data: deleted with its run, rebuilt by a full replay whenever
    it is missing, stale (``version``) or cannot absorb a batch in sequence order.
    """

    run = models.OneToOneField(PlaytestRun, on_delete=models.CASCADE, primary_key=True, related_name="stream_state")
    version = models.CharField(max_length=120)
    last_sequence = models.PositiveIntegerField()
    event_count = models.PositiveIntegerField()
    stream = models.JSONField()
    summary = models.JSONField()


class PlaytestSession(models.Model):
    run = models.ForeignKey(PlaytestRun, on_delete=models.CASCADE, related_name="sessions")
    client_id = models.UUIDField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["run", "client_id"], name="playtest_session_per_run")]


class PlaytestEvent(models.Model):
    run = models.ForeignKey(PlaytestRun, on_delete=models.CASCADE, related_name="events")
    session = models.ForeignKey(PlaytestSession, on_delete=models.CASCADE, related_name="events")
    client_id = models.UUIDField()
    sequence = models.PositiveIntegerField()
    content_hash = models.CharField(max_length=64)
    payload = models.JSONField()
    size_bytes = models.PositiveIntegerField()

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(fields=["run", "client_id"], name="playtest_event_per_run"),
            models.UniqueConstraint(fields=["run", "sequence"], name="playtest_sequence_per_run"),
            models.CheckConstraint(
                condition=Q(sequence__gte=1, sequence__lte=LIMITS["max_sequence"]), name="playtest_event_sequence_limit"
            ),
        ]


class PlaytestComment(models.Model):
    run = models.ForeignKey(PlaytestRun, on_delete=models.CASCADE, related_name="comments")
    client_id = models.UUIDField()
    text = models.CharField(max_length=LIMITS["max_comment_characters"])
    redacted = models.BooleanField(default=False)
    content_hash = models.CharField(max_length=64, blank=True, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["run", "client_id"], name="playtest_comment_per_run")]


class PlaytestReceipt(models.Model):
    metadata_bytes = models.PositiveIntegerField(
        default=LIMITS["receipt_metadata_bytes"], db_default=LIMITS["receipt_metadata_bytes"], editable=False
    )
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(PlaytestProject, on_delete=models.PROTECT, related_name="receipts")
    run = models.ForeignKey(PlaytestRun, on_delete=models.CASCADE, related_name="receipts")
    batch_id = models.UUIDField()
    content_hash = models.CharField(max_length=64)
    accepted_events = models.PositiveIntegerField()
    accepted_comment = models.BooleanField(default=False)
    received_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "batch_id"], name="playtest_batch_per_project")]


class PlaytestBudget(models.Model):
    project = models.OneToOneField(PlaytestProject, on_delete=models.PROTECT, related_name="ingestion_budget")
    quota_day = models.DateField(null=True)
    daily_events = models.PositiveBigIntegerField(default=0)
    daily_bytes = models.PositiveBigIntegerField(default=0)
    retained_events = models.PositiveBigIntegerField(default=0)
    retained_bytes = models.PositiveBigIntegerField(default=0)


class PlaytestRateWindow(models.Model):
    key = models.CharField(primary_key=True, max_length=128)
    window_started_at = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)
    tokens = models.FloatField(default=6)
    refilled_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)


def validate_general_observation(value):
    """Durable design notes must not copy tester identifiers or raw payloads."""
    import re

    if re.search(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", value) or re.search(
        r"\b[^\s@]+@[^\s@]+\.[^\s@]+\b", value
    ):
        raise ValidationError(
            _("Summarize the observation without UUIDs or email addresses. Use the evidence reference to link a run.")
        )
    if re.search(r'"(?:tester_id|run_id|event_id|schema_version|clock)"\s*:', value):
        raise ValidationError(_("Do not copy telemetry payloads into a decision. Write a general observation."))


class PlaytestDecision(TimeStampedModel):
    """General design decisions survive evidence expiry; no telemetry snapshots."""

    round = models.ForeignKey(PlaytestRound, on_delete=models.PROTECT, related_name="decisions")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, editable=False)
    question = models.CharField(_("question"), max_length=1000, validators=[validate_general_observation])
    evidence_summary = models.TextField(
        _("observed evidence"), max_length=2000, validators=[validate_general_observation]
    )
    limitations = models.TextField(_("limitations"), max_length=2000, validators=[validate_general_observation])
    decision = models.TextField(_("gameplay decision"), max_length=2000, validators=[validate_general_observation])
    follow_up_plan = models.TextField(
        _("how it will be verified"), max_length=1000, validators=[validate_general_observation]
    )
    follow_up_build = models.ForeignKey(
        PlaytestBuild, on_delete=models.PROTECT, null=True, blank=True, related_name="follow_up_decisions"
    )
    follow_up_round = models.ForeignKey(
        PlaytestRound, on_delete=models.PROTECT, null=True, blank=True, related_name="follow_up_decisions"
    )
    evidence_run = models.ForeignKey(
        PlaytestRun, on_delete=models.SET_NULL, null=True, blank=True, related_name="design_decisions"
    )
    evidence_attached = models.BooleanField(default=False, editable=False)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def clean(self):
        super().clean()
        if not self.round_id:
            return
        project_id = self.round.build.project_id
        if self.evidence_run_id:
            if self.evidence_run.round_id != self.round_id or self.evidence_run.project_id != project_id:
                raise ValidationError({"evidence_run": _("Evidence must belong to this round and game.")})
            if self.evidence_run.expires_at <= timezone.now():
                raise ValidationError({"evidence_run": _("Evidence has expired.")})
            self.evidence_attached = True
        if self.follow_up_build_id and self.follow_up_build.project_id != project_id:
            raise ValidationError({"follow_up_build": _("The build must belong to this game.")})
        if self.follow_up_round_id:
            follow_up = self.follow_up_round
            if follow_up.build.project_id != project_id:
                raise ValidationError({"follow_up_round": _("The round must belong to this game.")})
            if follow_up.pk == self.round_id:
                raise ValidationError({"follow_up_round": _("Choose a different follow-up round.")})
            if self.follow_up_build_id and follow_up.build_id != self.follow_up_build_id:
                raise ValidationError({"follow_up_round": _("The round does not match the selected build.")})
            self.follow_up_build = follow_up.build

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)


class PlaytestTrafficHour(models.Model):
    """Fourteen-day operational aggregates; no project/tester/run identifiers."""

    hour = models.DateTimeField(primary_key=True)
    requests = models.PositiveBigIntegerField(default=0)
    posts = models.PositiveBigIntegerField(default=0)
    received_bytes = models.PositiveBigIntegerField(default=0)
    accepted_events = models.PositiveBigIntegerField(default=0)
    accepted_payload_bytes = models.PositiveBigIntegerField(default=0)
    duplicates = models.PositiveBigIntegerField(default=0)
    rejected = models.PositiveBigIntegerField(default=0)
    conflicts = models.PositiveBigIntegerField(default=0)
    throttled = models.PositiveBigIntegerField(default=0)
    server_errors = models.PositiveBigIntegerField(default=0)
    total_ms = models.PositiveBigIntegerField(default=0)
    max_ms = models.PositiveBigIntegerField(default=0)
    lt50 = models.PositiveBigIntegerField(default=0)
    lt100 = models.PositiveBigIntegerField(default=0)
    lt250 = models.PositiveBigIntegerField(default=0)
    lt500 = models.PositiveBigIntegerField(default=0)
    lt1000 = models.PositiveBigIntegerField(default=0)
    lt2500 = models.PositiveBigIntegerField(default=0)
    ge2500 = models.PositiveBigIntegerField(default=0)


class PlaytestOperatorPurge(TimeStampedModel):
    """Audit row for telemetry deleted by an operator before its expiry.

    Records who, when, why and how much, per project. Never stores run, tester,
    session or event identifiers, payloads or comments.
    """

    class Scope(models.TextChoices):
        ROUND = "round", _("Round")
        RUN = "run", _("Run")
        TESTER = "tester", _("Tester")

    class Reason(models.TextChoices):
        FABRICATED_DATA = "fabricated_data", _("Fabricated or test data")
        QUOTA_FLOODING = "quota_flooding", _("Quota flooding")
        PLAYER_REQUEST = "player_request", _("Player deletion request")
        OPERATOR_ERROR = "operator_error", _("Operator configuration error")

    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
        editable=False,
        verbose_name=_("operator"),
    )
    # Survives deletion of the operator's account.
    operator_username = models.CharField(_("operator username"), max_length=150, editable=False)
    reason = models.CharField(_("reason"), max_length=32, choices=Reason.choices, editable=False)
    scope = models.CharField(_("scope"), max_length=16, choices=Scope.choices, editable=False)
    project = models.ForeignKey(
        PlaytestProject, on_delete=models.PROTECT, related_name="operator_purges", editable=False
    )
    round = models.ForeignKey(
        PlaytestRound, on_delete=models.PROTECT, null=True, blank=True, related_name="operator_purges", editable=False
    )
    completed_at = models.DateTimeField(_("completed at"), null=True, blank=True, editable=False)
    deleted_runs = models.PositiveIntegerField(_("deleted runs"), default=0, editable=False)
    deleted_events = models.PositiveBigIntegerField(_("deleted events"), default=0, editable=False)
    deleted_comments = models.PositiveIntegerField(_("deleted comments"), default=0, editable=False)
    released_bytes = models.PositiveBigIntegerField(_("released bytes"), default=0, editable=False)

    class Meta:
        verbose_name = _("operator purge")
        verbose_name_plural = _("operator purges")
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(reason__in=["fabricated_data", "quota_flooding", "player_request", "operator_error"]),
                name="playtest_operator_purge_reason",
            ),
            models.CheckConstraint(
                condition=Q(scope__in=["round", "run", "tester"]), name="playtest_operator_purge_scope"
            ),
        ]


class PlaytestErasure(models.Model):
    """Privacy-preserving erasure ledger for tester-scoped operator purges.

    Stores only ``sha256(round_id || ":" || tester_uuid)`` (random 122-bit tester UUIDs;
    no pepper) so scheduled purge and backup restores re-delete erased testers without
    retaining raw player identifiers.
    """

    round = models.ForeignKey(PlaytestRound, on_delete=models.PROTECT, related_name="erasures", editable=False)
    tester_hash = models.CharField(max_length=64, editable=False)
    reason = models.CharField(max_length=32, choices=PlaytestOperatorPurge.Reason.choices, editable=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    expires_at = models.DateTimeField(db_index=True, editable=False)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["round", "tester_hash"], name="playtest_erasure_per_round_tester"),
            models.CheckConstraint(
                condition=Q(reason__in=["fabricated_data", "quota_flooding", "player_request", "operator_error"]),
                name="playtest_erasure_reason",
            ),
        ]
