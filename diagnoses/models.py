from django.db import models
from django.conf import settings


class Diagnosis(models.Model):
    """Диагноз — привязан к этапу, одинаков для всех снимков внутри этапа."""

    stage = models.ForeignKey(
        "studies.Stage",
        on_delete=models.CASCADE,
        related_name="diagnoses",
        verbose_name="Этап",
    )

    tag_group = models.ForeignKey(
        "studies.TagGroup",
        on_delete=models.PROTECT,
        verbose_name="Группа тегов",
    )

    diagnosis_text = models.TextField(verbose_name="Текст диагноза")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Диагноз"
        verbose_name_plural = "Диагнозы"

    def __str__(self):
        return f"{self.stage} — {self.diagnosis_text[:50]}"


class ToothDiagnosisMark(models.Model):
    """Отметка эксперта: диагноз присутствует на конкретном зубе."""

    stage_study = models.ForeignKey(
        "studies.StageStudy",
        on_delete=models.CASCADE,
        related_name="tooth_marks",
        verbose_name="Задача этапа",
    )
    diagnosis = models.ForeignKey(
        Diagnosis,
        on_delete=models.CASCADE,
        verbose_name="Диагноз",
    )
    tooth_number = models.PositiveSmallIntegerField(verbose_name="Номер зуба")
    expert = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="tooth_marks",
        verbose_name="Эксперт",
    )
    is_present = models.BooleanField(default=False, verbose_name="Присутствует")

    class Meta:
        verbose_name = "Отметка зуба"
        verbose_name_plural = "Отметки зубов"
        constraints = [
            models.UniqueConstraint(
                fields=["stage_study", "diagnosis", "tooth_number", "expert"],
                name="uniq_mark_per_expert",
            )
        ]

    def __str__(self):
        return f"{self.expert} / {self.diagnosis} / зуб {self.tooth_number}"


class ToothDiagnosisMarkHistory(models.Model):
    """История изменений отметок зубов."""

    class Action(models.TextChoices):
        CREATE = "CREATE", "Создано"
        UPDATE = "UPDATE", "Изменено"
        DELETE = "DELETE", "Удалено"

    stage_study = models.ForeignKey(
        "studies.StageStudy",
        on_delete=models.CASCADE,
        related_name="mark_history",
        verbose_name="Задача этапа",
    )
    diagnosis = models.ForeignKey(
        Diagnosis,
        on_delete=models.CASCADE,
        verbose_name="Диагноз",
    )
    tooth_number = models.PositiveSmallIntegerField(verbose_name="Номер зуба")
    expert = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="mark_history",
        verbose_name="Эксперт",
    )
    is_present = models.BooleanField(verbose_name="Присутствует")
    action = models.CharField(
        max_length=10,
        choices=Action.choices,
        verbose_name="Действие",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "История отметки"
        verbose_name_plural = "История отметок"
        indexes = [
            models.Index(fields=["stage_study", "diagnosis"]),
            models.Index(fields=["expert"]),
        ]

    def __str__(self):
        return f"{self.action} / {self.expert} / зуб {self.tooth_number}"