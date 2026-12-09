"""Тесты сценариев разметки и прав доступа.

Кладите файл как `studies/tests.py` (или `studies/tests/test_workflow.py`).
Запуск:
    python manage.py test studies

Часть тестов помечена `@expectedFailure` — они описывают поведение, которого
сейчас нет (см. находки D-4, D-6, D-7 из код-ревью). После исправления
уберите декоратор: тест начнёт падать как «неожиданно прошёл» и напомнит
об этом сам.
"""

from unittest import expectedFailure

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from diagnoses.models import Diagnosis, ToothDiagnosisMark, ToothDiagnosisMarkHistory
from studies.models import Stage, StageStudy, StageStudyStatus, Study, TagGroup

User = get_user_model()


class WorkflowTestCase(TestCase):
    """Общая фикстура: этап, снимок, задача и три пользователя."""

    @classmethod
    def setUpTestData(cls):
        cls.annotator = User.objects.create_user(
            username='annotator', password='pass12345', role=User.Roles.ANNOTATOR)
        cls.expert = User.objects.create_user(
            username='expert', password='pass12345', role=User.Roles.EXPERT)
        cls.admin = User.objects.create_user(
            username='admin', password='pass12345', role=User.Roles.ADMIN)

        cls.stage = Stage.objects.create(name='Этап 2', order=2)
        cls.other_stage = Stage.objects.create(name='Этап 3', order=3)

        cls.study = Study.objects.create(title='Пациент А')
        cls.stage_study = StageStudy.objects.create(
            stage=cls.stage, study=cls.study)

        cls.tag_group = TagGroup.objects.create(name='Импланты')
        cls.diagnosis = Diagnosis.objects.create(
            stage=cls.stage, tag_group=cls.tag_group, diagnosis_text='Кариес')
        # Диагноз чужого этапа — не должен приниматься на этой задаче.
        cls.foreign_diagnosis = Diagnosis.objects.create(
            stage=cls.other_stage, tag_group=cls.tag_group, diagnosis_text='Пульпит')


class TakeStudyTests(WorkflowTestCase):

    def test_annotator_takes_study(self):
        """Разметчик берёт задачу: NEW -> IN_PROGRESS."""
        self.client.force_login(self.annotator)
        self.client.get(reverse('take_study', args=[self.stage.pk, self.stage_study.pk]))

        self.stage_study.refresh_from_db()
        self.assertEqual(self.stage_study.status, StageStudyStatus.IN_PROGRESS)

    def test_expert_cannot_take_study(self):
        """Эксперт не берёт задачи в работу."""
        self.client.force_login(self.expert)
        response = self.client.get(
            reverse('take_study', args=[self.stage.pk, self.stage_study.pk]))

        self.assertEqual(response.status_code, 403)
        self.stage_study.refresh_from_db()
        self.assertEqual(self.stage_study.status, StageStudyStatus.NEW)

    def test_take_study_does_not_reset_progress(self):
        """Повторное взятие не откатывает задачу, ушедшую на проверку."""
        self.stage_study.status = StageStudyStatus.UNDER_REVIEW
        self.stage_study.save(update_fields=['status'])

        self.client.force_login(self.annotator)
        self.client.get(reverse('take_study', args=[self.stage.pk, self.stage_study.pk]))

        self.stage_study.refresh_from_db()
        self.assertEqual(self.stage_study.status, StageStudyStatus.UNDER_REVIEW)


class FinishAnnotationTests(WorkflowTestCase):

    def test_finish_moves_in_progress_to_review(self):
        self.stage_study.status = StageStudyStatus.IN_PROGRESS
        self.stage_study.save(update_fields=['status'])

        self.client.force_login(self.annotator)
        self.client.post(
            reverse('finish_annotation', args=[self.stage.pk, self.stage_study.pk]))

        self.stage_study.refresh_from_db()
        self.assertEqual(self.stage_study.status, StageStudyStatus.UNDER_REVIEW)

    def test_finish_does_nothing_for_new_task(self):
        """Нельзя сдать задачу, которую никто не брал в работу."""
        self.client.force_login(self.annotator)
        self.client.post(
            reverse('finish_annotation', args=[self.stage.pk, self.stage_study.pk]))

        self.stage_study.refresh_from_db()
        self.assertEqual(self.stage_study.status, StageStudyStatus.NEW)

    def test_get_request_does_not_change_status(self):
        """Смена статуса — только по POST."""
        self.stage_study.status = StageStudyStatus.IN_PROGRESS
        self.stage_study.save(update_fields=['status'])

        self.client.force_login(self.annotator)
        self.client.get(
            reverse('finish_annotation', args=[self.stage.pk, self.stage_study.pk]))

        self.stage_study.refresh_from_db()
        self.assertEqual(self.stage_study.status, StageStudyStatus.IN_PROGRESS)


class ToggleMarkTests(WorkflowTestCase):

    def _toggle(self, tooth=11, diagnosis=None, value='1'):
        return self.client.post(
            reverse('toggle_mark', args=[self.stage.pk, self.stage_study.pk]),
            {
                'diagnosis_id': (diagnosis or self.diagnosis).pk,
                'tooth': tooth,
                'value': value,
            })

    def test_expert_sets_mark_and_history(self):
        self.client.force_login(self.expert)
        response = self._toggle()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['ok'])
        self.assertTrue(
            ToothDiagnosisMark.objects.filter(
                stage_study=self.stage_study,
                diagnosis=self.diagnosis,
                tooth_number=11,
                expert=self.expert,
                is_present=True).exists())
        self.assertEqual(
            ToothDiagnosisMarkHistory.objects.filter(stage_study=self.stage_study).count(), 1)

    def test_repeated_same_value_does_not_grow_history(self):
        """Повторный клик с тем же значением не должен плодить записи."""
        self.client.force_login(self.expert)
        self._toggle()
        self._toggle()

        self.assertEqual(
            ToothDiagnosisMarkHistory.objects.filter(stage_study=self.stage_study).count(), 1)

    def test_annotator_cannot_set_mark(self):
        self.client.force_login(self.annotator)
        response = self._toggle()

        self.assertEqual(response.status_code, 403)
        self.assertFalse(ToothDiagnosisMark.objects.exists())

    def test_get_is_not_allowed(self):
        self.client.force_login(self.expert)
        response = self.client.get(
            reverse('toggle_mark', args=[self.stage.pk, self.stage_study.pk]))
        self.assertEqual(response.status_code, 405)

    def test_marks_of_two_experts_are_independent(self):
        other_expert = User.objects.create_user(
            username='expert2', password='pass12345', role=User.Roles.EXPERT)

        self.client.force_login(self.expert)
        self._toggle(tooth=11)
        self.client.force_login(other_expert)
        self._toggle(tooth=12)

        self.assertEqual(ToothDiagnosisMark.objects.count(), 2)

    # ── Находка D-7: вход не валидируется ────────────────────────────────────

    @expectedFailure
    def test_invalid_tooth_number_is_rejected(self):
        """Зуба 99 не существует — отметка не должна создаваться."""
        self.client.force_login(self.expert)
        response = self._toggle(tooth=99)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(ToothDiagnosisMark.objects.exists())

    @expectedFailure
    def test_diagnosis_from_another_stage_is_rejected(self):
        """Диагноз чужого этапа не должен приниматься на этой задаче."""
        self.client.force_login(self.expert)
        response = self._toggle(diagnosis=self.foreign_diagnosis)

        self.assertEqual(response.status_code, 400)
        self.assertFalse(ToothDiagnosisMark.objects.exists())


class MatrixAccessTests(WorkflowTestCase):

    def test_each_role_gets_a_matrix(self):
        url = reverse('matrix', args=[self.stage.pk, self.stage_study.pk])
        for user in (self.annotator, self.expert, self.admin):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_annotator_matrix_is_read_only(self):
        self.client.force_login(self.annotator)
        response = self.client.get(reverse('matrix', args=[self.stage.pk, self.stage_study.pk]))
        self.assertFalse(response.context['editable'])

    def test_annotator_cannot_edit_final_matrix(self):
        self.client.force_login(self.annotator)
        response = self.client.post(
            reverse('toggle_final_mark', args=[self.stage.pk, self.stage_study.pk]),
            {'diagnosis_id': self.diagnosis.pk, 'tooth': 11, 'value': '1'})
        self.assertEqual(response.status_code, 403)

    def test_history_is_closed_for_annotator(self):
        self.client.force_login(self.annotator)
        response = self.client.get(
            reverse('mark_history', args=[self.stage.pk, self.stage_study.pk]))
        self.assertEqual(response.status_code, 403)


class RolesTests(TestCase):

    @expectedFailure
    def test_roles_used_in_views_exist(self):
        """Все роли, которые проверяются во view'ах, должны быть в модели.

        Находка D-6: `matrix_final`, `toggle_final_mark` и `mark_history`
        проверяют роль HEAD_EXPERT, которой в `User.Roles` нет.
        """
        roles_checked_in_views = {'ADMIN', 'EXPERT', 'ANNOTATOR', 'HEAD_EXPERT'}
        declared_roles = set(User.Roles.values)
        self.assertEqual(
            roles_checked_in_views - declared_roles,
            set(),
            'Во view\'ах проверяются роли, которых нет в User.Roles')
