from django.db import models
from django.conf import settings

from studies.models import Study


class SegmentationStatus(models.TextChoices):
    DRAFT = "DRAFT", "Черновик"
    SUBMITTED = "SUBMITTED", "Отправлена на проверку"
    APPROVED = "APPROVED", "Принята"
    REJECTED = "REJECTED", "Отклонена"


class Segmentation(models.Model):

    study = models.ForeignKey(
        Study,
        on_delete=models.CASCADE,
        related_name="segmentations"
    )

    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="segmentations"
    )

    file = models.FileField(
        upload_to="segmentations/"
    )

    status = models.CharField(
        max_length=20,
        choices=SegmentationStatus.choices,
        default=SegmentationStatus.SUBMITTED
    )

    review_comment = models.TextField(
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    reviewed_at = models.DateTimeField(
        null=True,
        blank=True
    )

    def __str__(self):
        return f"{self.study} - {self.annotator}"