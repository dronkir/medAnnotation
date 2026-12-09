from django.db import models
from django.conf import settings


class Stage(models.Model):
    name = models.CharField(max_length=255, verbose_name="Название")
    order = models.PositiveIntegerField(default=0, verbose_name="Порядок")

    class Meta:
        ordering = ["order"]
        verbose_name = "Этап"
        verbose_name_plural = "Этапы"

    def __str__(self):
        return self.name


class TagGroup(models.Model):
    name = models.CharField(max_length=100, unique=True, verbose_name="Название")
    description = models.TextField(blank=True, verbose_name="Описание")

    class Meta:
        verbose_name = "Группа тегов"
        verbose_name_plural = "Группы тегов"

    def __str__(self):
        return self.name


class Study(models.Model):
    """Снимок — создаётся один раз, может быть привязан к нескольким этапам."""

    title = models.CharField(max_length=255, verbose_name="Название")

    source_file = models.FileField(
        upload_to="study_sources/%Y/%m/",
        null=True,
        blank=True,
        verbose_name="Исходный файл",
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создано")

    class Meta:
        verbose_name = "Снимок"
        verbose_name_plural = "Снимки"
        ordering = ["title"]

    def __str__(self):
        return self.title


class StageStudyStatus(models.TextChoices):
    NEW = "NEW", "Новое"
    IN_PROGRESS = "IN_PROGRESS", "В работе"
    UNDER_REVIEW = "UNDER_REVIEW", "На проверке"
    APPROVED = "APPROVED", "Принято"
    REJECTED = "REJECTED", "Отклонено"


class StageStudy(models.Model):
    """Привязка снимка к этапу — отдельная задача со своим статусом и описанием."""

    stage = models.ForeignKey(
        Stage,
        on_delete=models.PROTECT,
        related_name="stage_studies",
        verbose_name="Этап",
    )

    study = models.ForeignKey(
        Study,
        on_delete=models.PROTECT,
        related_name="stage_studies",
        verbose_name="Снимок",
    )

    description = models.TextField(
        blank=True,
        verbose_name="Описание",
    )

    status = models.CharField(
        max_length=20,
        choices=StageStudyStatus.choices,
        default=StageStudyStatus.NEW,
        verbose_name="Статус",
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Создано")

    class Meta:
        verbose_name = "Задача этапа"
        verbose_name_plural = "Задачи этапа"
        ordering = ["stage__order", "study__title"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "study"],
                name="unique_stage_study",
            )
        ]

    def __str__(self):
        return f"{self.stage} — {self.study}"


class StageStudyRequirement(models.Model):
    """Требования к разметке задачи по конкретной группе тегов."""

    stage_study = models.ForeignKey(
        StageStudy,
        on_delete=models.CASCADE,
        related_name="requirements",
    )

    tag_group = models.ForeignKey(
        TagGroup,
        on_delete=models.CASCADE,
        verbose_name="Группа тегов",
    )

    segmentation_required = models.BooleanField(
        default=True,
        verbose_name="Требуется сегментация",
    )

    diagnosis_required = models.BooleanField(
        default=True,
        verbose_name="Требуется диагноз",
    )

    class Meta:
        verbose_name = "Требование к задаче"
        verbose_name_plural = "Требования к задаче"
        constraints = [
            models.UniqueConstraint(
                fields=["stage_study", "tag_group"],
                name="unique_stage_study_tag_group",
            )
        ]

    def __str__(self):
        return f"{self.stage_study} — {self.tag_group}"


class StageStudyFile(models.Model):
    """Файл разметки, загруженный конкретным разметчиком по задаче этапа."""

    class FileStatus(models.TextChoices):
        UPLOADED = "UPLOADED", "Загружен"
        ACCEPTED = "ACCEPTED", "Принят"
        REJECTED = "REJECTED", "Отклонён"

    stage_study = models.ForeignKey(
        StageStudy,
        on_delete=models.CASCADE,
        related_name="files",
        verbose_name="Задача этапа",
    )

    annotator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="stage_study_files",
        verbose_name="Разметчик",
    )

    file = models.FileField(
        upload_to="study_files/%Y/%m/",
        verbose_name="Файл",
    )

    status = models.CharField(
        max_length=20,
        choices=FileStatus.choices,
        default=FileStatus.UPLOADED,
        verbose_name="Статус",
    )

    review_comment = models.TextField(
        blank=True,
        verbose_name="Комментарий эксперта",
    )

    uploaded_at = models.DateTimeField(auto_now_add=True, verbose_name="Загружен")

    class Meta:
        verbose_name = "Файл разметки"
        verbose_name_plural = "Файлы разметки"
        constraints = [
            models.UniqueConstraint(
                fields=["stage_study", "annotator"],
                name="unique_stage_study_file_per_annotator",
            )
        ]

    def __str__(self):
        return f"{self.stage_study} — {self.annotator}"


class FinalToothDiagnosisMark(models.Model):
    """Итоговая матрица, сформированная главным экспертом/админом."""

    stage_study = models.ForeignKey(
        StageStudy,
        on_delete=models.CASCADE,
        related_name="final_marks",
    )
    diagnosis = models.ForeignKey(
        "diagnoses.Diagnosis",
        on_delete=models.CASCADE,
        related_name="final_marks",
    )
    tooth_number = models.PositiveSmallIntegerField()
    is_present = models.BooleanField(default=False)
    set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("stage_study", "diagnosis", "tooth_number")]
        verbose_name = "Итоговая отметка зуба"