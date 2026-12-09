"""Тесты распределения локальных файлов разметки по задачам (`studies/imports.py`)."""

import csv
import io
import shutil
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, TransactionTestCase

from studies.imports import Action, build_plan, apply_plan, normalize_text
from studies.models import Stage, Study, StageStudy, StageStudyFile, StageStudyStatus

User = get_user_model()


class ImportBase(TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.stage = Stage.objects.create(name='Этап 2', order=2)
        self.other_stage = Stage.objects.create(name='Этап 3', order=3)
        self.rasul = User.objects.create_user('rasul', role=User.Roles.ANNOTATOR)
        self.egor = User.objects.create_user('egor', role=User.Roles.ANNOTATOR)
        self.expert = User.objects.create_user('expert', role=User.Roles.EXPERT)
        self.ss_a = self._task('Абдулова Аида Мукаиловна 2002.11.29')
        self.ss_b = self._task('kuznecov_sergej_1969_09_11')

    def _task(self, title, stage=None):
        study = Study.objects.create(title=title)
        return StageStudy.objects.create(stage=stage or self.stage, study=study)

    def _put(self, annotator, patient, name='Segmentation.seg.nrrd', data=b'seg'):
        path = self.root / annotator / patient / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def _plan(self, **kw):
        return {(i.annotator_dir, i.patient_dir): i
                for i in build_plan(self.root, self.stage, **kw)}


class NormalizeTests(TestCase):

    def test_gdrive_suffix_and_separators(self):
        self.assertEqual(
            normalize_text('Abdulova Aida.Mukailovna-2002_11_29-20250621T145602Z-1-001'),
            'abdulova_aida_mukailovna_2002_11_29')

    def test_cyrillic_title_and_folder_match(self):
        self.assertEqual(normalize_text('Абдулова Аида Мукаиловна 2002.11.29'),
                         normalize_text('абдулова_аида_мукаиловна_2002_11_29'))


class PlanTests(ImportBase):

    def test_create_for_matching_folder(self):
        self._put('rasul', 'абдулова_аида_мукаиловна_2002_11_29-20250621T145602Z-1-001')
        item = self._plan()[('rasul', 'абдулова_аида_мукаиловна_2002_11_29-20250621T145602Z-1-001')]
        self.assertEqual(item.action, Action.CREATE)
        self.assertEqual(item.stage_study_id, self.ss_a.pk)
        self.assertEqual(item.user_id, self.rasul.pk)

    def test_plan_changes_nothing(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        build_plan(self.root, self.stage)
        self.assertFalse(StageStudyFile.objects.exists())

    def test_unknown_user(self):
        self._put('Расул', 'kuznecov_sergej_1969_09_11')
        item = self._plan()[('Расул', 'kuznecov_sergej_1969_09_11')]
        self.assertEqual(item.action, Action.SKIP)
        self.assertIn('нет пользователя', item.reason)

    def test_username_case_insensitive(self):
        self._put('Rasul', 'kuznecov_sergej_1969_09_11')
        self.assertEqual(self._plan()[('Rasul', 'kuznecov_sergej_1969_09_11')].action,
                         Action.CREATE)

    def test_not_annotator(self):
        self._put('expert', 'kuznecov_sergej_1969_09_11')
        item = self._plan()[('expert', 'kuznecov_sergej_1969_09_11')]
        self.assertEqual(item.action, Action.SKIP)
        self.assertIn('EXPERT', item.reason)

    def test_no_task_on_stage(self):
        self._task('ivanov_ivan_1980_01_01', stage=self.other_stage)
        self._put('rasul', 'ivanov_ivan_1980_01_01')
        item = self._plan()[('rasul', 'ivanov_ivan_1980_01_01')]
        self.assertEqual(item.action, Action.SKIP)
        self.assertIn('нет задачи этапа', item.reason)

    def test_no_seg_file(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11', name='Segmentation.nrrd')
        item = self._plan()[('rasul', 'kuznecov_sergej_1969_09_11')]
        self.assertIn('нет файлов', item.reason)

    def test_custom_pattern(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11', name='Segmentation.nrrd')
        item = self._plan(pattern='*.nrrd')[('rasul', 'kuznecov_sergej_1969_09_11')]
        self.assertEqual(item.action, Action.CREATE)

    def test_several_different_files_skipped(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11', name='a.seg.nrrd', data=b'1')
        self._put('rasul', 'kuznecov_sergej_1969_09_11', name='b.seg.nrrd', data=b'2')
        item = self._plan()[('rasul', 'kuznecov_sergej_1969_09_11')]
        self.assertEqual(item.action, Action.SKIP)
        self.assertIn('несколько разных файлов', item.reason)

    def test_identical_copies_merged(self):
        p = 'kuznecov_sergej_1969_09_11'
        self._put('rasul', p, name='DICOM/Segmentation.seg.nrrd', data=b'same')
        self._put('rasul', p, name=f'{p}/DICOM/Segmentation.seg.nrrd', data=b'same')
        item = self._plan()[('rasul', p)]
        self.assertEqual(item.action, Action.CREATE)
        self.assertIn('одинаковые копии', item.note)

    def test_pick_newest(self):
        import os
        p = 'kuznecov_sergej_1969_09_11'
        old = self._put('rasul', p, name='DICOM/Segmentation.seg.nrrd', data=b'old')
        new = self._put('rasul', p, name='DICOM/Segmentation_.seg.nrrd', data=b'new')
        os.utime(old, (1_700_000_000, 1_700_000_000))
        os.utime(new, (1_800_000_000, 1_800_000_000))
        self.assertEqual(self._plan()[('rasul', p)].action, Action.SKIP)
        item = self._plan(pick_newest=True)[('rasul', p)]
        self.assertEqual(item.action, Action.CREATE)
        self.assertEqual(item.source_path, str(new))
        self.assertIn('самый новый из 2', item.note)

    def test_pick_newest_tie_skipped(self):
        import os
        p = 'kuznecov_sergej_1969_09_11'
        a = self._put('rasul', p, name='a.seg.nrrd', data=b'1')
        b = self._put('rasul', p, name='b.seg.nrrd', data=b'2')
        for f in (a, b):
            os.utime(f, (1_700_000_000, 1_700_000_000))
        item = self._plan(pick_newest=True)[('rasul', p)]
        self.assertEqual(item.action, Action.SKIP)
        self.assertIn('одной датой', item.reason)

    def test_nested_file_found(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11', name='sub/Segmentation.seg.nrrd')
        self.assertEqual(self._plan()[('rasul', 'kuznecov_sergej_1969_09_11')].action,
                         Action.CREATE)

    def test_only_seg_nrrd_taken_from_cluttered_folder(self):
        patient = 'kuznecov_sergej_1969_09_11'
        target = self._put('rasul', patient, data=b'real')
        for junk in ('Segmentation.nrrd', 'Segmentation.labels.csv', 'scene.mrml',
                     'Volume.nii.gz', 'notes.txt', 'screenshot.png',
                     'Segmentation.seg.nrrd.bak', '._Segmentation.seg.nrrd',
                     '.DS_Store', '~$tmp.seg.nrrd', '_del_old/Segmentation.seg.nrrd',
                     'Data/Volume.nrrd'):
            self._put('rasul', patient, name=junk)
        item = self._plan()[('rasul', patient)]
        self.assertEqual(item.action, Action.CREATE)
        self.assertEqual(item.source_path, str(target))

    def test_extension_case_insensitive(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11', name='Segmentation.SEG.NRRD')
        self.assertEqual(self._plan()[('rasul', 'kuznecov_sergej_1969_09_11')].action,
                         Action.CREATE)

    def test_ambiguous_task_title(self):
        self._task('Kuznecov Sergej 1969.09.11')  # нормализуется так же, как ss_b
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        item = self._plan()[('rasul', 'kuznecov_sergej_1969_09_11')]
        self.assertIn('несколько задач', item.reason)

    def test_two_folders_one_task_different_files(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11', data=b'1')
        self._put('rasul', 'Kuznecov Sergej 1969_09_11-20250621T145602Z-1-002', data=b'2')
        plan = self._plan()
        for item in plan.values():
            self.assertEqual(item.action, Action.SKIP)
            self.assertIn('несколько папок', item.reason)

    def test_two_folders_one_task_identical(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11', data=b'same')
        self._put('rasul', 'Kuznecov Sergej 1969_09_11-20250621T145602Z-1-002', data=b'same')
        actions = sorted(i.action for i in self._plan().values())
        self.assertEqual(actions, [Action.CREATE, Action.SKIP])

    def test_two_folders_one_task_pick_newest(self):
        import os
        old = self._put('rasul', 'kuznecov_sergej_1969_09_11', data=b'1')
        new = self._put('rasul', 'Kuznecov Sergej 1969_09_11-20250621T145602Z-1-002', data=b'2')
        os.utime(old, (1_700_000_000, 1_700_000_000))
        os.utime(new, (1_800_000_000, 1_800_000_000))
        plan = self._plan(pick_newest=True)
        created = [i for i in plan.values() if i.action == Action.CREATE]
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].source_path, str(new))

    def test_loose_match(self):
        task = self._task('Глушко_Татьяна_Анатольевна_1958_03_23', stage=self.stage)
        banatova = self._task('Банатова_Юлия_Борисовна_1981_02_05', stage=self.stage)
        bobr = self._task('Бобрецов_Николай_Владимирович_1977_09_20', stage=self.stage)
        gas = self._task('Гасанова_Ульвил_Арифовна_1987_10_22', stage=self.stage)
        folders = {
            'Глушко_Татьяна_Анатольевна_1958_03_23_NNTViewer&DICOM-20250920T112227Z-1-001': task,
            'Банатова_Юлия Борисовна_1981_2_5-20250721T191259Z-1-001': banatova,
            '20240522_Бобрецов_Николай_Владимирович_1977_09_20': bobr,
            'Гасанова_Ульвил_Арифовна_19871022_DICOM-20250617T095639Z-1-001': gas,
        }
        for i, name in enumerate(folders):
            self._put('rasul', name, data=str(i).encode())
        plan = self._plan()
        for name, expected in folders.items():
            item = plan[('rasul', name)]
            self.assertEqual(item.action, Action.CREATE, item.reason)
            self.assertEqual(item.stage_study_id, expected.pk)
            self.assertIn('упрощённому', item.note)

    def test_exact_match_preferred_over_loose(self):
        exact = self._task('20240522_Бобрецов_Николай_Владимирович_1977_09_20', stage=self.stage)
        self._task('Бобрецов_Николай_Владимирович_1977_09_20', stage=self.stage)
        self._put('rasul', '20240522_Бобрецов_Николай_Владимирович_1977_09_20')
        item = self._plan()[('rasul', '20240522_Бобрецов_Николай_Владимирович_1977_09_20')]
        self.assertEqual(item.stage_study_id, exact.pk)
        self.assertEqual(item.note, '')

    def test_skipped_prefixes(self):
        self._put('_del_rasul', 'kuznecov_sergej_1969_09_11')
        self._put('rasul', '_del_kuznecov_sergej_1969_09_11')
        self.assertEqual(self._plan(), {})

    def test_annotator_filter(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        self._put('egor', 'kuznecov_sergej_1969_09_11')
        self.assertEqual(list(self._plan(annotators=['egor'])), [('egor', 'kuznecov_sergej_1969_09_11')])

    def test_existing_file_replaced(self):
        StageStudyFile.objects.create(stage_study=self.ss_b, annotator=self.rasul,
                                      file=ContentFile(b'old', name='old.seg.nrrd'),
                                      status=StageStudyFile.FileStatus.REJECTED)
        self._put('rasul', 'kuznecov_sergej_1969_09_11', data=b'new')
        self.assertEqual(self._plan()[('rasul', 'kuznecov_sergej_1969_09_11')].action,
                         Action.REPLACE)

    def test_identical_file_skipped(self):
        StageStudyFile.objects.create(stage_study=self.ss_b, annotator=self.rasul,
                                      file=ContentFile(b'same', name='x.seg.nrrd'))
        self._put('rasul', 'kuznecov_sergej_1969_09_11', data=b'same')
        item = self._plan()[('rasul', 'kuznecov_sergej_1969_09_11')]
        self.assertEqual(item.action, Action.SKIP)
        self.assertIn('идентичный', item.reason)

    def test_accepted_kept_unless_flag(self):
        StageStudyFile.objects.create(stage_study=self.ss_b, annotator=self.rasul,
                                      file=ContentFile(b'old', name='x.seg.nrrd'),
                                      status=StageStudyFile.FileStatus.ACCEPTED)
        self._put('rasul', 'kuznecov_sergej_1969_09_11', data=b'new')
        key = ('rasul', 'kuznecov_sergej_1969_09_11')
        self.assertEqual(self._plan()[key].action, Action.SKIP)
        self.assertEqual(self._plan(replace_accepted=True)[key].action, Action.REPLACE)

    def test_other_annotator_file_not_counted(self):
        StageStudyFile.objects.create(stage_study=self.ss_b, annotator=self.egor,
                                      file=ContentFile(b'e', name='x.seg.nrrd'))
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        self.assertEqual(self._plan()[('rasul', 'kuznecov_sergej_1969_09_11')].action,
                         Action.CREATE)


class MultiStageTests(ImportBase):
    """Поиск пациента сразу по нескольким этапам (например, 2 и 4)."""

    def test_patient_goes_to_stage_where_task_exists(self):
        only_other = self._task('ivanov_ivan_1980_01_01', stage=self.other_stage)
        self._put('rasul', 'ivanov_ivan_1980_01_01')
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        plan = {i.patient_dir: i for i in build_plan(self.root, [self.stage, self.other_stage])}
        self.assertEqual(plan['ivanov_ivan_1980_01_01'].stage_study_id, only_other.pk)
        self.assertEqual(plan['ivanov_ivan_1980_01_01'].stage_name, 'Этап 3')
        self.assertEqual(plan['kuznecov_sergej_1969_09_11'].stage_study_id, self.ss_b.pk)
        self.assertEqual(plan['kuznecov_sergej_1969_09_11'].stage_name, 'Этап 2')

    def test_patient_on_both_stages_skipped(self):
        StageStudy.objects.create(stage=self.other_stage, study=self.ss_b.study)
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        item = build_plan(self.root, [self.stage, self.other_stage])[0]
        self.assertEqual(item.action, Action.SKIP)
        self.assertIn('нескольких этапах', item.reason)

    def test_existing_file_found_on_other_stage(self):
        other = self._task('ivanov_ivan_1980_01_01', stage=self.other_stage)
        StageStudyFile.objects.create(stage_study=other, annotator=self.rasul,
                                      file=ContentFile(b'old', name='o.seg.nrrd'))
        self._put('rasul', 'ivanov_ivan_1980_01_01', data=b'new')
        item = build_plan(self.root, [self.stage, self.other_stage])[0]
        self.assertEqual(item.action, Action.REPLACE)

    def test_command_comma_separated_stages(self):
        self._task('ivanov_ivan_1980_01_01', stage=self.other_stage)
        self._put('rasul', 'ivanov_ivan_1980_01_01')
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        out = io.StringIO()
        report = self.root.parent / f'{self.root.name}_ms.csv'
        self.addCleanup(lambda: report.unlink(missing_ok=True))
        call_command('import_annotations', '--root', str(self.root),
                     '--stage', f'{self.stage.pk},{self.other_stage.pk}',
                     '--report', str(report), stdout=out)
        self.assertIn('Загружено файлов: 2', out.getvalue())
        self.assertIn('По этапам:', out.getvalue())
        self.assertEqual(StageStudyFile.objects.filter(stage_study__stage=self.other_stage).count(), 1)


class ApplyTests(ImportBase):

    def test_create_uploads_and_moves_task(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11', data=b'payload')
        apply_plan(build_plan(self.root, self.stage))
        f = StageStudyFile.objects.get(stage_study=self.ss_b, annotator=self.rasul)
        self.assertEqual(f.status, StageStudyFile.FileStatus.UPLOADED)
        self.assertEqual(f.file.read(), b'payload')
        self.assertTrue(f.file.name.endswith('.seg.nrrd'))
        self.ss_b.refresh_from_db()
        self.assertEqual(self.ss_b.status, StageStudyStatus.IN_PROGRESS)

    def test_keep_status(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        apply_plan(build_plan(self.root, self.stage), advance_status=False)
        self.ss_b.refresh_from_db()
        self.assertEqual(self.ss_b.status, StageStudyStatus.NEW)

    def test_review_status_not_touched(self):
        self.ss_b.status = StageStudyStatus.UNDER_REVIEW
        self.ss_b.save()
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        apply_plan(build_plan(self.root, self.stage))
        self.ss_b.refresh_from_db()
        self.assertEqual(self.ss_b.status, StageStudyStatus.UNDER_REVIEW)

    def test_replace_resets_status_and_comment(self):
        f = StageStudyFile.objects.create(
            stage_study=self.ss_b, annotator=self.rasul,
            file=ContentFile(b'old', name='old.seg.nrrd'),
            status=StageStudyFile.FileStatus.REJECTED, review_comment='переделать')
        self._put('rasul', 'kuznecov_sergej_1969_09_11', data=b'new')
        apply_plan(build_plan(self.root, self.stage))
        f.refresh_from_db()
        self.assertEqual(f.status, StageStudyFile.FileStatus.UPLOADED)
        self.assertEqual(f.review_comment, '')
        self.assertEqual(f.file.read(), b'new')
        self.assertEqual(StageStudyFile.objects.count(), 1)

    def test_rerun_is_idempotent(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        apply_plan(build_plan(self.root, self.stage))
        second = build_plan(self.root, self.stage)
        self.assertTrue(all(i.action == Action.SKIP for i in second))
        self.assertEqual(StageStudyFile.objects.count(), 1)

    def test_error_in_one_item_does_not_stop_others(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        self._put('egor', 'kuznecov_sergej_1969_09_11')
        items = build_plan(self.root, self.stage)
        Path(items[0].source_path).unlink()  # файл пропал между планом и применением
        apply_plan(items)
        self.assertTrue(items[0].result.startswith('ошибка'))
        self.assertEqual(items[1].result, 'ok')
        self.assertEqual(StageStudyFile.objects.count(), 1)


class CollectTests(ImportBase):

    def setUp(self):
        super().setUp()
        self.dest = Path(tempfile.mkdtemp()) / 'upload'
        self.addCleanup(shutil.rmtree, self.dest.parent, ignore_errors=True)

    def _tree(self, base):
        return sorted(str(p.relative_to(base)) for p in base.rglob('*') if p.is_file())

    def test_only_ready_files_collected_clean(self):
        patient = 'Kuznecov Sergej 1969.09.11-20250621T145602Z-1-001'
        self._put('rasul', patient, data=b'real')
        for junk in ('Segmentation.nrrd', 'Segmentation.labels.csv', 'scene.mrml',
                     '._Segmentation.seg.nrrd', 'Data/Volume.nrrd'):
            self._put('rasul', patient, name=junk)
        self._put('rasul', 'nobody_1900_01_01')            # нет задачи
        self._put('Расул', 'kuznecov_sergej_1969_09_11')   # нет пользователя
        self._put('egor', 'kuznecov_sergej_1969_09_11', name='a.seg.nrrd', data=b'1')
        self._put('egor', 'kuznecov_sergej_1969_09_11', name='b.seg.nrrd', data=b'2')  # два файла

        from studies.imports import collect_plan
        items = build_plan(self.root, self.stage)
        total = collect_plan(items, self.dest)

        self.assertEqual(self._tree(self.dest), [
            '_plan.csv',
            'rasul/kuznecov_sergej_1969_09_11/Segmentation.seg.nrrd',
        ])
        self.assertEqual(total, 4)
        self.assertFalse(StageStudyFile.objects.exists())

    def test_collected_folder_imports_on_server(self):
        """Полный цикл: собрать локально → импортировать собранное."""
        self._put('rasul', 'Абдулова Аида Мукаиловна 2002.11.29', data=b'a')
        self._put('egor', 'kuznecov_sergej_1969_09_11-20250621T145602Z-1-001', data=b'b')
        from studies.imports import collect_plan
        collect_plan(build_plan(self.root, self.stage), self.dest)

        items = apply_plan(build_plan(self.dest, self.stage))
        self.assertEqual([i.result for i in items], ['ok', 'ok'])
        self.assertEqual(
            StageStudyFile.objects.get(stage_study=self.ss_a, annotator=self.rasul).file.read(),
            b'a')

    def test_non_empty_dest_refused(self):
        self.dest.mkdir()
        (self.dest / 'old.txt').write_text('x')
        from studies.imports import collect_plan
        with self.assertRaises(FileExistsError):
            collect_plan([], self.dest)

    def test_command_collect_never_writes_db(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        out = io.StringIO()
        call_command('import_annotations', '--root', str(self.root), '--stage',
                     str(self.stage.pk), '--collect-to', str(self.dest),
                     '--report', str(self.dest.parent / 'r.csv'), stdout=out)
        self.assertIn('Собрано для заливки: 1', out.getvalue())
        self.assertFalse(StageStudyFile.objects.exists())
        self.ss_b.refresh_from_db()
        self.assertEqual(self.ss_b.status, StageStudyStatus.NEW)

    def test_command_rejects_dest_inside_root(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        with self.assertRaises(CommandError):
            call_command('import_annotations', '--root', str(self.root), '--stage',
                         str(self.stage.pk), '--collect-to', str(self.root / 'out'),
                         stdout=io.StringIO())


class OldFileCleanupTests(TransactionTestCase):
    """on_commit срабатывает только в TransactionTestCase."""

    def test_old_file_deleted_after_replace(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        stage = Stage.objects.create(name='s')
        ss = StageStudy.objects.create(stage=stage, study=Study.objects.create(title='p1'))
        user = User.objects.create_user('rasul', role=User.Roles.ANNOTATOR)
        f = StageStudyFile.objects.create(stage_study=ss, annotator=user,
                                          file=ContentFile(b'old', name='old.seg.nrrd'))
        old_name, storage = f.file.name, f.file.storage
        (root / 'rasul' / 'p1').mkdir(parents=True)
        (root / 'rasul' / 'p1' / 'Segmentation.seg.nrrd').write_bytes(b'new')
        apply_plan(build_plan(root, stage))
        self.assertFalse(storage.exists(old_name))


class CommandTests(ImportBase):

    def _run(self, *args):
        out = io.StringIO()
        report = self.root.parent / f'{self.root.name}_report.csv'
        self.addCleanup(lambda: report.unlink(missing_ok=True))
        call_command('import_annotations', '--root', str(self.root),
                     '--report', str(report), *args, stdout=out, stderr=io.StringIO())
        with report.open(encoding='utf-8-sig') as fh:
            rows = list(csv.DictReader(fh, delimiter=';'))
        return out.getvalue(), rows

    def test_dry_run_writes_report_only(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        self._put('rasul', 'nobody_1900_01_01')
        out, rows = self._run('--stage', str(self.stage.pk), '--dry-run')
        self.assertIn('dry-run', out)
        self.assertFalse(StageStudyFile.objects.exists())
        self.assertEqual({r['action'] for r in rows}, {'CREATE', 'SKIP'})

    def test_stage_by_name(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        out, rows = self._run('--stage', 'Этап 2')
        self.assertIn('Загружено файлов: 1', out)
        self.assertEqual(rows[0]['result'], 'ok')

    def test_unknown_stage(self):
        self._put('rasul', 'kuznecov_sergej_1969_09_11')
        with self.assertRaises(CommandError):
            self._run('--stage', '999')

    def test_missing_root(self):
        with self.assertRaises(CommandError):
            call_command('import_annotations', '--root', '/nonexistent/x',
                         '--stage', str(self.stage.pk), stdout=io.StringIO())