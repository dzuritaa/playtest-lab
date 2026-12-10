"""Private configuration and durable, project-scoped telemetry records."""

from datetime import timedelta
from urllib.parse import urlsplit
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.core.models import TimeStampedModel

from .contract import LIMITS
from .permissions import is_active_user, is_operator


class ValidatedConfiguration(TimeStampedModel):
    class Meta:
        abstract = True

    def previous_values(self, fields):
        if self._state.adding:
            return None
        old = type(self).objects.filter(pk=self.pk).values(*fields).first()
        if old is None:
            raise ValidationError("No se puede cambiar el identificador de esta configuración.")
        return old

    def require_unchanged(self, old, fields):
        changed = [field for field in fields if old[field] != getattr(self, field)]
        if changed:
            raise ValidationError("La identidad y el contexto de esta configuración no se pueden cambiar.")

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
        verbose_name="juego",
    )
    is_enabled = models.BooleanField("habilitado", default=False)
    is_archived = models.BooleanField("archivado", default=False)

    objects = ProjectQuerySet.as_manager()

    class Meta:
        verbose_name = "proyecto de Playtest Lab"
        verbose_name_plural = "proyectos de Playtest Lab"
        ordering = ["project__title", "pk"]
        permissions = [("manage_playtests", "Puede administrar Playtest Lab")]
        constraints = [
            models.CheckConstraint(
                condition=~Q(is_enabled=True, is_archived=True),
                name="playtest_archive_disables_project",
            )
        ]

    def clean(self):
        super().clean()
        if self.is_enabled and self.is_archived:
            raise ValidationError({"is_enabled": "Deshabilita el proyecto antes de archivarlo."})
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


class PlaytestMembership(TimeStampedModel):
    class Role(models.TextChoices):
        READER = "reader", "Lector"
        REVIEWER = "reviewer", "Revisor"

    project = models.ForeignKey(
        PlaytestProject, on_delete=models.CASCADE, related_name="memberships", verbose_name="proyecto"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="playtest_memberships",
        verbose_name="cuenta de usuario",
    )
    role = models.CharField("rol", max_length=16, choices=Role.choices, default=Role.READER)
    is_active = models.BooleanField("acceso activo", default=True)

    class Meta:
        verbose_name = "asignación de Playtest Lab"
        verbose_name_plural = "asignaciones de Playtest Lab"
        constraints = [
            models.UniqueConstraint(fields=["project", "user"], name="playtest_one_assignment_per_user"),
            models.CheckConstraint(condition=Q(role__in=["reader", "reviewer"]), name="playtest_valid_membership_role"),
        ]

    def __str__(self):
        return f"Cuenta {self.user_id} · {self.project} · {self.get_role_display()}"


class PlaytestBuild(ValidatedConfiguration):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        PlaytestProject, on_delete=models.PROTECT, related_name="builds", verbose_name="proyecto"
    )
    label = models.CharField("build", max_length=120)
    source_revision = models.CharField("commit o identificador de exportación", max_length=128)
    adapter = models.CharField("adaptador", max_length=40, default="awakening-1")
    ruleset = models.CharField("reglas", max_length=40, default="alignment-1")
    # Editable after creation: notes describe the export, they do not identify it.
    release_notes = models.TextField(
        "cambios de esta build",
        max_length=4000,
        blank=True,
        help_text="Versión, fecha, qué cambió respecto de la build anterior y por qué. Se muestra a quienes revisan sus rondas.",
    )

    class Meta:
        verbose_name = "build de playtest"
        verbose_name_plural = "builds de playtest"
        ordering = ["-created_at"]

    def clean(self):
        super().clean()
        from .adapters import ADAPTERS

        if self.adapter not in ADAPTERS:
            raise ValidationError({"adapter": "Adaptador desconocido."})
        if self.ruleset not in ADAPTERS[self.adapter].rulesets:
            raise ValidationError({"ruleset": "Las reglas no corresponden al adaptador de este juego."})
        fields = ["project_id", "source_revision", "adapter", "ruleset"]
        old = self.previous_values(fields)
        if old:
            self.require_unchanged(old, fields)

    def __str__(self):
        return f"{self.label} · {self.project}"


class PlaytestRound(ValidatedConfiguration):
    MAX_OPEN_DAYS = LIMITS["max_round_open_days"]
    LATE_UPLOAD_DAYS = LIMITS["late_upload_days"]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    build = models.ForeignKey(PlaytestBuild, on_delete=models.PROTECT, related_name="rounds", verbose_name="build")
    collection_id = models.UUIDField(
        "identificador público de recolección", default=uuid.uuid4, unique=True, editable=False
    )
    label = models.CharField("ronda", max_length=120)
    question = models.CharField("pregunta de diseño", max_length=2000)
    player_profile = models.CharField("perfil de jugador buscado", max_length=1000, blank=True)
    browser_origin = models.URLField("origen HTTPS de la build", blank=True, max_length=200)
    opened_at = models.DateTimeField("apertura", null=True, blank=True, editable=False)
    closes_at = models.DateTimeField("cierre previsto", null=True, blank=True)
    closed_at = models.DateTimeField("cierre anticipado", null=True, blank=True, editable=False)
    comments_enabled = models.BooleanField("permitir comentarios", default=True)
    collection_paused = models.BooleanField("recepción pausada", default=True)
    collection_revoked_at = models.DateTimeField("recolección revocada", null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "ronda de playtest"
        verbose_name_plural = "rondas de playtest"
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

    def clean(self):
        super().clean()
        if self.browser_origin:
            try:
                parsed = urlsplit(self.browser_origin)
                parsed.port
            except ValueError:
                raise ValidationError({"browser_origin": "El origen HTTPS no es válido."}) from None
            if (
                parsed.scheme != "https"
                or not parsed.netloc
                or parsed.username
                or parsed.password
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValidationError({"browser_origin": "Usa solo el origen HTTPS, sin ruta ni barra final."})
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
        ]
        old = self.previous_values(fields)
        if old:
            self.require_unchanged(old, ["build_id", "collection_id"])
            if old["opened_at"] is not None:
                self.require_unchanged(old, ["opened_at", "closes_at", "question", "player_profile", "browser_origin"])
            for field in ("closed_at", "collection_revoked_at"):
                if old[field] is not None:
                    self.require_unchanged(old, [field])
        if self.opened_at:
            if not self.closes_at or not self.opened_at < self.closes_at <= self.opened_at + timedelta(
                days=self.MAX_OPEN_DAYS
            ):
                raise ValidationError(
                    {"closes_at": "El cierre debe ocurrir después de abrir y dentro de los siguientes 30 días."}
                )
        if self.closed_at and (
            not self.opened_at or not self.closes_at or not self.opened_at <= self.closed_at <= self.closes_at
        ):
            raise ValidationError("El cierre anticipado debe estar dentro de la ventana de la ronda.")

    @property
    def status(self):
        if self.opened_at is None:
            return "draft"
        if self.closed_at is not None or timezone.now() >= self.closes_at:
            return "closed"
        return "open"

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
                raise ValidationError("Esta ronda ya se abrió o fue revocada. Crea otra ronda para continuar.")
            if not current.build.project.is_enabled or current.build.project.is_archived:
                raise ValidationError("Habilita el proyecto antes de abrir la ronda.")
            current.opened_at = timezone.now()
            current.save()
        self.refresh_from_db()

    def close(self):
        with transaction.atomic():
            current = type(self).objects.select_for_update().get(pk=self.pk)
            if current.opened_at is None:
                raise ValidationError("La ronda todavía no está abierta.")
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

    class Meta:
        constraints = [models.UniqueConstraint(fields=["round", "client_id"], name="playtest_tester_per_round")]


class RunQuerySet(models.QuerySet):
    def visible_to(self, user):
        return self.filter(project__in=PlaytestProject.objects.visible_to(user), expires_at__gt=timezone.now())


class PlaytestRun(models.Model):
    project = models.ForeignKey(PlaytestProject, on_delete=models.PROTECT, related_name="runs")
    round = models.ForeignKey(PlaytestRound, on_delete=models.PROTECT, related_name="runs")
    tester = models.ForeignKey(PlaytestTester, on_delete=models.PROTECT, related_name="runs")
    client_id = models.UUIDField()
    coverage = models.CharField(max_length=16, choices=[("from_start", "Desde inicio"), ("partial", "Parcial")])
    first_received_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(db_index=True)
    has_gaps = models.BooleanField(default=True)
    # Derived observations expire/delete with the run; never an independent archive.
    summary = models.JSONField(default=dict, db_default={}, editable=False)
    summary_version = models.CharField(max_length=40, blank=True, db_default="", editable=False)
    objects = RunQuerySet.as_manager()

    def clean(self):
        super().clean()
        if self.round_id and self.project_id != self.round.build.project_id:
            raise ValidationError({"project": "Run and round must belong to the same project."})
        if self.tester_id and self.tester.round_id != self.round_id:
            raise ValidationError({"tester": "Tester and run must belong to the same round."})

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "client_id"], name="playtest_run_per_project")]
        indexes = [
            models.Index(fields=["round", "expires_at"], name="playtest_run_round_expiry"),
            models.Index(fields=["project", "expires_at"], name="playtest_run_project_expiry"),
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
            "Resume la observación sin UUID ni correos. Usa la referencia de evidencia para vincular una partida."
        )
    if re.search(r'"(?:tester_id|run_id|event_id|schema_version|clock)"\s*:', value):
        raise ValidationError("No copies payloads de telemetría en una decisión. Escribe una observación general.")


class PlaytestDecision(TimeStampedModel):
    """General design decisions survive evidence expiry; no telemetry snapshots."""

    round = models.ForeignKey(PlaytestRound, on_delete=models.PROTECT, related_name="decisions")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, editable=False)
    question = models.CharField("pregunta", max_length=1000, validators=[validate_general_observation])
    evidence_summary = models.TextField(
        "evidencia observada", max_length=2000, validators=[validate_general_observation]
    )
    limitations = models.TextField("limitaciones", max_length=2000, validators=[validate_general_observation])
    decision = models.TextField("decisión de gameplay", max_length=2000, validators=[validate_general_observation])
    follow_up_plan = models.TextField("cómo se comprobará", max_length=1000, validators=[validate_general_observation])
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
                raise ValidationError({"evidence_run": "La evidencia debe pertenecer a esta ronda y juego."})
            if self.evidence_run.expires_at <= timezone.now():
                raise ValidationError({"evidence_run": "La evidencia ya venció."})
            self.evidence_attached = True
        if self.follow_up_build_id and self.follow_up_build.project_id != project_id:
            raise ValidationError({"follow_up_build": "La build debe pertenecer a este juego."})
        if self.follow_up_round_id:
            follow_up = self.follow_up_round
            if follow_up.build.project_id != project_id:
                raise ValidationError({"follow_up_round": "La ronda debe pertenecer a este juego."})
            if follow_up.pk == self.round_id:
                raise ValidationError({"follow_up_round": "Elige una ronda de seguimiento diferente."})
            if self.follow_up_build_id and follow_up.build_id != self.follow_up_build_id:
                raise ValidationError({"follow_up_round": "La ronda no corresponde a la build seleccionada."})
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
