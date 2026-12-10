from django.contrib import admin

from .models import Project, Studio


@admin.register(Studio)
class StudioAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "owner", "created_at")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("title", "studio", "slug", "created_at")
    list_filter = ("studio",)
    prepopulated_fields = {"slug": ("title",)}
