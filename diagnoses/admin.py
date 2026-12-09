from django.contrib import admin
from .models import Diagnosis


@admin.register(Diagnosis)
class DiagnosisAdmin(admin.ModelAdmin):
    list_display = ("id", "stage", "tag_group", "diagnosis_text", "created_at")
    search_fields = ("diagnosis_text",)
    list_filter = ("tag_group", "stage")