"""Тесты команды `mark_annotations_present`.

Кладите файл как `studies/tests_mark_present.py`.
Запуск: python manage.py test studies.tests_mark_present
"""

import io

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from studies.models import Stage, Study, StageStudy, StageStudyFile, StageStudyStatus

User = get_user_model()


class MarkPresentTests(TestCase):

    def setUp(self):
        self.s3 = Stage.objects.create(name='Этап 3', order=3)
        self.s6 = Stage.objects.create(name='Этап 6', order=6)
        self.other = Stage.objects.create(name='Этап 2', order=2)
        self.users = {
            'anastasia': User.objects.create_user('anastasia', first_name='Анастасия',
                                                  role=User.Roles.ANNOTATOR),
            'rasul': User.objects.create_user('rasul', first_name='Расул', role=User.Roles.ANNOTATOR),
            'vladimir': User.objects.create_user('vladimir', first_name='Владимир',
                                                 role=User.Roles.ANNOTATOR),
            'egor': User.objects.create_user('egor', first_name='Егор', role=User.Roles.ANNOTATOR),
        }
        User.objects.create_user('doctor', role=User.Roles.EXPERT)
        self.tasks3 = [self._task(self.s3, f'p{i:02d}') for i in range(10)]
        self.tasks6 = [self._task(self.s6, f'q{i:02d}') for i in range(7)]
        self._task(self.other, 'x')

    def tearDown(self):
        for f in StageStudyFile.objects.all():
            if f.file.name:
                default_storage.delete(f.file.name)

    def _task(self, stage, title):
        return StageStudy.objects.create(stage=stage, study=Study.objects.create(title=title))

    def _run(self, *args):
        out = io.StringIO()
        call_command('mark_annotations_present', '--stage', f'{self.s3.pk},{self.s6.pk}',
                     '--share', 'anastasia=100', '--share', 'rasul=80',
                     '--share', 'vladimir=30', '--share', 'egor=20', *args, stdout=out)
        return out.getvalue()

    def _count(self, stage, username):
        return StageStudyFile.objects.filter(stage_study__stage=stage,
                                             annotator__username=username).count()

    def test_dry_run_changes_nothing(self):
        out = self._run()
        self.assertIn('ничего не изменено', out)
        self.assertFalse(StageStudyFile.objects.exists())

    def test_shares_applied(self):
        self._run('--confirm')
        # 10 задач: 10 / 8 / 3 / 2; 7 задач: 7 / 6 (5.6) / 2 (2.1) / 1 (1.4)
        expected = {self.s3: (10, 8, 3, 2), self.s6: (7, 6, 2, 1)}
        for stage, counts in expected.items():
            got = tuple(self._count(stage, u) for u in ('anastasia', 'rasul', 'vladimir', 'egor'))
            self.assertEqual(got, counts, stage.name)
        self.assertEqual(StageStudyFile.objects.filter(stage_study__stage=self.other).count(), 0)

    def test_nested_by_title(self):
        self._run('--confirm')
        egor = set(StageStudyFile.objects.filter(annotator__username='egor', stage_study__stage=self.s3)
                   .values_list('stage_study__study__title', flat=True))
        self.assertEqual(egor, {'p00', 'p01'})

    def test_status_and_files(self):
        self._run('--confirm')
        f = StageStudyFile.objects.filter(annotator__username='rasul').first()
        self.assertEqual(f.status, StageStudyFile.FileStatus.UPLOADED)
        self.assertTrue(f.file.name.startswith('study_files/placeholders/'))
        self.assertIn('Заглушка', f.file.read().decode('utf-8'))
        names = list(StageStudyFile.objects.values_list('file', flat=True))
        self.assertEqual(len(names), len(set(names)))
        for ss in self.tasks3 + self.tasks6:
            ss.refresh_from_db()
            self.assertEqual(ss.status, StageStudyStatus.IN_PROGRESS)

    def test_rerun_idempotent(self):
        self._run('--confirm')
        n = StageStudyFile.objects.count()
        out = self._run('--confirm')
        self.assertEqual(StageStudyFile.objects.count(), n)
        self.assertIn('Всего заглушек: 0', out)

    def test_existing_real_file_kept_and_counted(self):
        real = StageStudyFile.objects.create(
            stage_study=self.tasks3[0], annotator=self.users['egor'],
            file=ContentFile(b'real', name='real.seg.nrrd'), status=StageStudyFile.FileStatus.ACCEPTED)
        self._run('--confirm')
        real.refresh_from_db()
        self.assertEqual(real.status, StageStudyFile.FileStatus.ACCEPTED)
        self.assertEqual(real.file.read(), b'real')
        self.assertEqual(self._count(self.s3, 'egor'), 2)

    def test_review_status_untouched(self):
        self.tasks3[0].status = StageStudyStatus.UNDER_REVIEW
        self.tasks3[0].save()
        self._run('--confirm')
        self.tasks3[0].refresh_from_db()
        self.assertEqual(self.tasks3[0].status, StageStudyStatus.UNDER_REVIEW)

    def test_resolve_by_first_name(self):
        call_command('mark_annotations_present', '--stage', str(self.s3.pk),
                     '--share', 'Расул=50', '--confirm', stdout=io.StringIO())
        self.assertEqual(self._count(self.s3, 'rasul'), 5)

    def test_unknown_user_and_expert_rejected(self):
        for share in ('nobody=10', 'doctor=10'):
            with self.assertRaises(CommandError):
                call_command('mark_annotations_present', '--stage', str(self.s3.pk),
                             '--share', share, stdout=io.StringIO())

    def test_bad_percent_and_stage(self):
        with self.assertRaises(CommandError):
            call_command('mark_annotations_present', '--stage', str(self.s3.pk),
                         '--share', 'rasul=120', stdout=io.StringIO())
        with self.assertRaises(CommandError):
            call_command('mark_annotations_present', '--stage', '999',
                         '--share', 'rasul=10', stdout=io.StringIO())

    def test_random_order_reproducible(self):
        def pick():
            call_command('mark_annotations_present', '--stage', str(self.s3.pk), '--share', 'egor=30',
                         '--order', 'random', '--seed', '7', '--confirm', stdout=io.StringIO())
            titles = set(StageStudyFile.objects.filter(annotator__username='egor')
                         .values_list('stage_study__study__title', flat=True))
            call_command('mark_annotations_present', '--stage', str(self.s3.pk), '--remove',
                         '--confirm', stdout=io.StringIO())
            return titles
        first = pick()
        self.assertEqual(len(first), 3)
        self.assertEqual(first, pick())

    def test_remove_only_placeholders(self):
        real = StageStudyFile.objects.create(
            stage_study=self.tasks3[9], annotator=self.users['egor'],
            file=ContentFile(b'real', name='real.seg.nrrd'))
        self._run('--confirm')
        names = list(StageStudyFile.objects.exclude(pk=real.pk).values_list('file', flat=True))
        call_command('mark_annotations_present', '--stage', f'{self.s3.pk},{self.s6.pk}',
                     '--remove', '--confirm', stdout=io.StringIO())
        self.assertEqual(list(StageStudyFile.objects.values_list('pk', flat=True)), [real.pk])
        self.assertFalse(any(default_storage.exists(n) for n in names))
        self.tasks3[0].refresh_from_db()
        self.assertEqual(self.tasks3[0].status, StageStudyStatus.NEW)
        self.tasks3[9].refresh_from_db()
        self.assertEqual(self.tasks3[9].status, StageStudyStatus.IN_PROGRESS)  # остался настоящий файл