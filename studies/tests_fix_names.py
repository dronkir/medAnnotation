"""Тесты команды fix_numbered_filenames: убираем браузерные ` (N)` из имён файлов."""

import os
import shutil
import tempfile
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.test import TestCase, override_settings

from studies.management.commands.fix_numbered_filenames import fixed_name
from studies.models import Stage, StageStudy, StageStudyFile, Study

User = get_user_model()


class FixedNameTests(TestCase):

    def test_number_inside_seg_nrrd(self):
        self.assertEqual(fixed_name('study_files/2026/10/Segmentation.seg (17).nrrd'),
                         'study_files/2026/10/Segmentation.seg.nrrd')

    def test_number_with_django_tail(self):
        self.assertEqual(fixed_name('a/Segmentation.seg (17)_AbC1234.nrrd'),
                         'a/Segmentation_AbC1234.seg.nrrd')

    def test_number_before_extension(self):
        self.assertEqual(fixed_name('a/Segmentation (3).seg.nrrd'), 'a/Segmentation.seg.nrrd')

    def test_other_files(self):
        self.assertEqual(fixed_name('s/scan (2).zip'), 's/scan.zip')

    def test_clean_name_is_untouched(self):
        for name in ('a/Segmentation.seg.nrrd', 'a/Segmentation_zp2wVXa.seg.nrrd', 'a/(1)/x.nrrd'):
            self.assertEqual(fixed_name(name), name)


class CommandTests(TestCase):

    def setUp(self):
        # Свежее хранилище на каждый тест: имена файлов у тестов совпадают,
        # и остатки соседнего теста заняли бы «чистое» имя.
        media_root = tempfile.mkdtemp(prefix='fix-names-tests-')
        self.addCleanup(shutil.rmtree, media_root, ignore_errors=True)
        settings_override = override_settings(MEDIA_ROOT=media_root)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.log = os.path.join(media_root, 'log.csv')

        self.stage = Stage.objects.create(name='2 этап', order=2)
        self.annotator = User.objects.create_user(
            username='vladimir', password='pwd', role=User.Roles.ANNOTATOR)

    def make_file(self, title, name, content=b'seg'):
        stored = default_storage.save(name, ContentFile(content))
        stage_study = StageStudy.objects.create(stage=self.stage, study=Study.objects.create(title=title))
        study_file = StageStudyFile.objects.create(stage_study=stage_study, annotator=self.annotator)
        StageStudyFile.objects.filter(pk=study_file.pk).update(file=stored)
        study_file.refresh_from_db()
        return study_file

    def run_command(self, *args):
        out = StringIO()
        call_command('fix_numbered_filenames', *args, '--log', self.log, stdout=out)
        return out.getvalue()

    def test_dry_run_changes_nothing(self):
        study_file = self.make_file('Пациент', 'study_files/Segmentation.seg (17).nrrd')

        output = self.run_command()

        study_file.refresh_from_db()
        self.assertEqual(study_file.file.name, 'study_files/Segmentation.seg (17).nrrd')
        self.assertTrue(default_storage.exists('study_files/Segmentation.seg (17).nrrd'))
        self.assertIn('Файлов к переименованию: 1', output)
        self.assertFalse(os.path.exists(self.log))

    def test_confirm_renames_file_and_record(self):
        study_file = self.make_file('Пациент', 'study_files/Segmentation.seg (17).nrrd', b'payload')

        self.run_command('--confirm')

        study_file.refresh_from_db()
        self.assertEqual(study_file.file.name, 'study_files/Segmentation.seg.nrrd')
        self.assertFalse(default_storage.exists('study_files/Segmentation.seg (17).nrrd'))
        with default_storage.open(study_file.file.name, 'rb') as fh:
            self.assertEqual(fh.read(), b'payload')
        self.assertTrue(os.path.exists(self.log))

    def test_existing_target_is_not_overwritten(self):
        other = self.make_file('Другой', 'study_files/Segmentation.seg.nrrd', b'other')
        numbered = self.make_file('Пациент', 'study_files/Segmentation.seg (2).nrrd', b'mine')

        self.run_command('--confirm')

        numbered.refresh_from_db()
        other.refresh_from_db()
        self.assertNotEqual(numbered.file.name, other.file.name)
        self.assertTrue(numbered.file.name.endswith('.seg.nrrd'))
        self.assertNotIn('(', numbered.file.name)
        with default_storage.open(other.file.name, 'rb') as fh:
            self.assertEqual(fh.read(), b'other')
        with default_storage.open(numbered.file.name, 'rb') as fh:
            self.assertEqual(fh.read(), b'mine')

    def test_shared_file_is_moved_once_for_all_rows(self):
        first = self.make_file('Пациент', 'study_files/Segmentation.seg (5).nrrd')
        second = StageStudyFile.objects.create(
            stage_study=StageStudy.objects.create(stage=self.stage, study=Study.objects.create(title='Ещё')),
            annotator=self.annotator)
        StageStudyFile.objects.filter(pk=second.pk).update(file=first.file.name)

        self.run_command('--confirm')

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.file.name, 'study_files/Segmentation.seg.nrrd')
        self.assertEqual(second.file.name, first.file.name)

    def test_missing_file_is_reported_and_kept(self):
        study_file = self.make_file('Пациент', 'study_files/Segmentation.seg (9).nrrd')
        default_storage.delete(study_file.file.name)

        output = self.run_command('--confirm')

        study_file.refresh_from_db()
        self.assertEqual(study_file.file.name, 'study_files/Segmentation.seg (9).nrrd')
        self.assertIn('файла нет в хранилище', output)

    def test_source_file_of_study_is_fixed_too(self):
        stored = default_storage.save('study_sources/scan (2).zip', ContentFile(b'zip'))
        study = Study.objects.create(title='Снимок')
        Study.objects.filter(pk=study.pk).update(source_file=stored)

        self.run_command('--confirm')

        study.refresh_from_db()
        self.assertEqual(study.source_file.name, 'study_sources/scan.zip')
