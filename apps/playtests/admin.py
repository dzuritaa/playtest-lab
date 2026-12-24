from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from .forms import BuildForm
from .models import (
    PlaytestBuild,
    PlaytestErasure,
    PlaytestMembership,
    PlaytestOperatorPurge,
    PlaytestProject,
    PlaytestRound,
)
from .permissions import is_operator


class OperatorAdmin(admin.ModelAdmin):
    """Standard model permissions alone must never grant Lab administration."""

    readonly_fields: tuple[str, ...] = ("created_at", "updated_at")

    def has_module_permission(self, request):
        return is_operator(request.user)

    def has_view_permission(self, request, obj=None):
        return is_operator(request.user)

    def has_add_permission(self, request):
        return is_operator(request.user)

    def has_change_permission(self, request, obj=None):
        return is_operator(request.user)

    def has_delete_permission(self, request, obj=None):
        # Configuration is archived; memberships are revoked via is_active.
        return False

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        return queryset if is_operator(request.user) else queryset.none()


@admin.register(PlaytestProject)
class PlaytestProjectAdmin(OperatorAdmin):
    list_display = ("project", "is_enabled", "is_archived")
    list_filter = ("is_enabled", "is_archived")
    search_fields = ("project__title", "project__studio__name")
    list_select_related = ("project__studio",)

    def get_readonly_fields(self, request, obj=None):
        return super().get_readonly_fields(request, obj) + (("project",) if obj else ())


@admin.register(PlaytestMembership)
class PlaytestMembershipAdmin(OperatorAdmin):
    list_display = ("project", "user", "role", "is_active")
    list_filter = ("role", "is_active")
    search_fields = ("project__project__title", "user__email", "user__username")
    list_select_related = ("project__project__studio", "user")


@admin.register(PlaytestBuild)
class PlaytestBuildAdmin(OperatorAdmin):
    form = BuildForm
    list_display = ("label", "project", "source_revision", "adapter", "created_at")
    search_fields = ("label", "project__project__title", "source_revision")
    list_select_related = ("project__project__studio",)

    def get_readonly_fields(self, request, obj=None):
        return super().get_readonly_fields(request, obj) + (
            ("project", "source_revision", "adapter", "ruleset", "telemetry_definition") if obj else ()
        )


@admin.register(PlaytestRound)
class PlaytestRoundAdmin(OperatorAdmin):
    list_display = ("label", "build", "is_test", "status", "closes_at", "collection_paused", "collection_revoked_at")
    list_filter = ("is_test", "collection_paused")
    search_fields = ("label", "build__label", "build__project__project__title")
    list_select_related = ("build__project__project__studio",)
    readonly_fields = OperatorAdmin.readonly_fields + (
        "collection_id",
        "opened_at",
        "closed_at",
        "collection_revoked_at",
        "status",
        "upload_deadline",
        "accepts_collection",
    )
    actions = ("open_rounds", "close_rounds", "revoke_collections")

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if obj:
            fields += ("build", "is_test")
            if obj.opened_at:
                fields += (
                    "closes_at",
                    "question",
                    "player_profile",
                    "browser_origin",
                    "comments_enabled",
                    "participant_limit",
                )
        return fields

    def _transition(self, request, queryset, method):
        for round_ in queryset:
            try:
                getattr(round_, method)()
            except ValidationError as exc:
                self.message_user(request, f"{round_.label}: {' '.join(exc.messages)}", messages.ERROR)
            else:
                self.log_change(request, round_, f"Playtest Lab: {method}")
                self.message_user(request, _("%(label)s: change saved.") % {"label": round_.label}, messages.SUCCESS)

    @admin.action(description=gettext_lazy("Open selected rounds"), permissions=["change"])
    def open_rounds(self, request, queryset):
        self._transition(request, queryset, "open")

    @admin.action(description=gettext_lazy("Close selected rounds"), permissions=["change"])
    def close_rounds(self, request, queryset):
        self._transition(request, queryset, "close")

    @admin.action(description=gettext_lazy("Revoke collection for selected rounds"), permissions=["change"])
    def revoke_collections(self, request, queryset):
        self._transition(request, queryset, "revoke")


@admin.register(PlaytestOperatorPurge)
class PlaytestOperatorPurgeAdmin(OperatorAdmin):
    """Read-only audit trail; records are written by `purge_playtest_telemetry --apply`."""

    list_display = (
        "created_at",
        "operator_username",
        "reason",
        "scope",
        "project",
        "round",
        "deleted_runs",
        "released_bytes",
        "completed_at",
    )
    list_filter = ("reason", "scope")
    list_select_related = ("project__project__studio", "round__build__project__project__studio")
    readonly_fields = (
        "created_at",
        "completed_at",
        "operator",
        "operator_username",
        "reason",
        "scope",
        "project",
        "round",
        "deleted_runs",
        "deleted_events",
        "deleted_comments",
        "released_bytes",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(PlaytestErasure)
class PlaytestErasureAdmin(OperatorAdmin):
    """Read-only erasure ledger; written by tester-scoped operator purges and `playtest_erasures apply`."""

    list_display = ("created_at", "round", "reason", "expires_at", "tester_hash")
    list_filter = ("reason",)
    list_select_related = ("round__build__project__project__studio",)
    readonly_fields = ("created_at", "round", "tester_hash", "reason", "expires_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
