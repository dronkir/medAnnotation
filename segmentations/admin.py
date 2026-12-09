from django.contrib import admin
from .models import Segmentation


@admin.register(Segmentation)
class SegmentationAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "study",
        "annotator",
        "status",
        "created_at",
    )

    list_filter = (
        "status",
    )