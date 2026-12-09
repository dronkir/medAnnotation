from django.contrib import admin

from .models import (
    Study,
    StageStudy,
    StageStudyFile,
    StageStudyRequirement,
    TagGroup,
    Stage,
)


@admin.register(Study)
class StudyAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "created_at")
    search_fields = ("title",)


@admin.register(StageStudy)
class StageStudyAdmin(admin.ModelAdmin):
    list_display = ("id", "study", "stage", "status", "created_at")
    list_filter = ("status", "stage")
    search_fields = ("study__title",)


@admin.register(StageStudyFile)
class StageStudyFileAdmin(admin.ModelAdmin):
    list_display = ("id", "stage_study", "annotator", "status", "uploaded_at")
    list_filter = ("status",)


@admin.register(TagGroup)
class TagGroupAdmin(admin.ModelAdmin):
    search_fields = ("name",)


@admin.register(StageStudyRequirement)
class StageStudyRequirementAdmin(admin.ModelAdmin):
    list_display = (
        "stage_study",
        "tag_group",
        "segmentation_required",
        "diagnosis_required",
    )


@admin.register(Stage)
class StageAdmin(admin.ModelAdmin):
    list_display = ("id", "name", "order")
    ordering = ("order",)