"""Тесты массовой выгрузки разметок со снимками.

Кладите файл как `studies/tests_export.py` — Django-раннер подхватит его
вместе с остальными `tests*.py`.

Проверяется главное, ради чего выгрузка делалась: период считается по дате
загрузки файла разметки, в архив уходят только полные пары «разметка +
снимок», а всё неполное видно в списке пропущенных с причиной.
"""

import shutil
import tempfile
import zipfile
from datetime import date, datetime, timedelta
from io import BytesIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from studies import exports
from studies.exports import ExportFilters, SkipReason
from studies.models import Stage, StageStudy, StageStudyFile, Study

User = get_user_model()

MEDIA_ROOT = tempfile.mkdtemp(prefix='export-tests-')


@override_settings(MEDIA_ROOT=MEDIA_ROOT)
class ExportTestCase(TestCase):
    """Общая фикстура: этап, разметчики, снимки с разметками."""

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(MEDIA_ROOT, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.stage = Stage.objects.create(name='2 этап', order=2)
        self.annotator = User.objects.create_user(
            username='vladimir', password='pwd', role=User.Roles.ANNOTATOR)
        self.expert = User.objects.create_user(
            username='expert', password='pwd', role=User.Roles.EXPERT)

    def make_pair(self, title, *, uploaded_on=None, annotation_name='Segmentation.seg.nrrd',
                  with_image=True, annotator=None, status=StageStudyFile.FileStatus.UPLOADED):
        """Создаёт снимок, задачу этапа и файл разметки.

        Аргументы:
            title: Название снимка (оно же имя пациента).
            uploaded_on: Дата, которой нужно пометить загрузку файла.
            annotation_name: Имя файла разметки.
            with_image: Прикладывать ли исходный файл снимка.
            annotator: Разметчик, по умолчанию `self.annotator`.
            status: Статус файла разметки.

        Возвращает:
            Созданный `StageStudyFile`.
        """
        study = Study.objects.create(title=title)
        if with_image:
            study.source_file.save(
                'img3d_0000.nii.gz', SimpleUploadedFile('img3d_0000.nii.gz', b'image-bytes'))
        stage_study = StageStudy.objects.create(stage=self.stage, study=study)

        study_file = StageStudyFile.objects.create(
            stage_study=stage_study,
            annotator=annotator or self.annotator,
            status=status,
            file=SimpleUploadedFile(annotation_name, b'segmentation-bytes'))

        if uploaded_on is not None:
            moment = datetime.combine(uploaded_on, datetime.min.time()) + timedelta(hours=12)
            if timezone.is_naive(moment):
                moment = timezone.make_aware(moment, timezone.get_current_timezone())
            # uploaded_at — auto_now_add, обычным save его не переписать.
            StageStudyFile.objects.filter(pk=study_file.pk).update(uploaded_at=moment)
            study_file.refresh_from_db()

        return study_file


class PeriodFilterTests(ExportTestCase):

    def test_period_includes_boundary_days(self):
        """Границы периода включаются: и первый день, и последний."""
        self.make_pair('Пациент А', uploaded_on=date(2026, 3, 1))
        self.make_pair('Пациент Б', uploaded_on=date(2026, 3, 15))
        self.make_pair('Пациент В', uploaded_on=date(2026, 3, 31))
        self.make_pair('Пациент Г', uploaded_on=date(2026, 4, 1))

        plan = exports.collect(ExportFilters(
            date_from=date(2026, 3, 1), date_to=date(2026, 3, 31)))

        self.assertEqual(plan.pairs_count, 3)
        self.assertNotIn('пациент_г', {item.patient for item in plan.items})

    def test_period_upper_bound_covers_whole_day(self):
        """Файл, загруженный в 23:50 последнего дня, в период попадает."""
        study_file = self.make_pair('Поздний', uploaded_on=date(2026, 3, 31))
        late = timezone.make_aware(
            datetime(2026, 3, 31, 23, 50), timezone.get_current_timezone())
        StageStudyFile.objects.filter(pk=study_file.pk).update(uploaded_at=late)

        plan = exports.collect(ExportFilters(
            date_from=date(2026, 3, 31), date_to=date(2026, 3, 31)))

        self.assertEqual(plan.pairs_count, 1)

    def test_open_period_takes_everything(self):
        self.make_pair('Пациент А', uploaded_on=date(2020, 1, 1))
        self.make_pair('Пациент Б', uploaded_on=date(2026, 9, 1))

        plan = exports.collect(ExportFilters())

        self.assertEqual(plan.pairs_count, 2)


class PairCompletenessTests(ExportTestCase):

    def test_full_pair_is_exported(self):
        self.make_pair('Иванов Иван Иванович 1980 01 01')

        plan = exports.collect(ExportFilters())

        self.assertEqual(plan.pairs_count, 1)
        self.assertFalse(plan.skipped)
        self.assertEqual(plan.items[0].patient, 'иванов_иван_иванович_1980_01_01')

    def test_annotation_without_image_is_skipped(self):
        self.make_pair('Без снимка', with_image=False)

        plan = exports.collect(ExportFilters())

        self.assertEqual(plan.pairs_count, 0)
        self.assertEqual(plan.skipped[0].reason, SkipReason.NO_IMAGE)

    def test_lost_annotation_file_is_skipped(self):
        study_file = self.make_pair('Потерянный файл')
        study_file.file.storage.delete(study_file.file.name)

        plan = exports.collect(ExportFilters())

        self.assertEqual(plan.pairs_count, 0)
        self.assertEqual(plan.skipped[0].reason, SkipReason.ANNOTATION_MISSING)

    def test_lost_image_file_is_skipped(self):
        study_file = self.make_pair('Снимок потерян')
        source = study_file.stage_study.study.source_file
        source.storage.delete(source.name)

        plan = exports.collect(ExportFilters())

        self.assertEqual(plan.pairs_count, 0)
        self.assertEqual(plan.skipped[0].reason, SkipReason.IMAGE_MISSING)

    def test_non_seg_nrrd_is_skipped_by_default(self):
        self.make_pair('Не тот формат', annotation_name='Segmentation.nrrd')

        plan = exports.collect(ExportFilters(seg_nrrd_only=True))

        self.assertEqual(plan.pairs_count, 0)
        self.assertEqual(plan.skipped[0].reason, SkipReason.NOT_SEG_NRRD)

    def test_non_seg_nrrd_passes_when_filter_is_off(self):
        self.make_pair('Не тот формат', annotation_name='Segmentation.nrrd')

        plan = exports.collect(ExportFilters(seg_nrrd_only=False))

        self.assertEqual(plan.pairs_count, 1)

    def test_status_filter(self):
        self.make_pair('Принятый', status=StageStudyFile.FileStatus.ACCEPTED)
        self.make_pair('Отклонённый', status=StageStudyFile.FileStatus.REJECTED)

        plan = exports.collect(ExportFilters(
            statuses=(StageStudyFile.FileStatus.ACCEPTED,)))

        self.assertEqual(plan.pairs_count, 1)
        self.assertEqual(plan.items[0].patient, 'принятый')


class ArchiveTests(ExportTestCase):

    def _zip_names(self, plan, **kwargs):
        buffer = BytesIO()
        exports.write_zip(plan, buffer, **kwargs)
        buffer.seek(0)
        with zipfile.ZipFile(buffer) as archive:
            return archive.namelist()

    def test_paired_layout_puts_files_together(self):
        self.make_pair('Петров Пётр')
        plan = exports.collect(ExportFilters())

        names = self._zip_names(plan, layout=exports.LAYOUT_PAIRED)

        self.assertIn('vladimir/петров_пётр/Segmentation.seg.nrrd', names)
        self.assertIn('vladimir/петров_пётр/image.nii.gz', names)

    def test_pipeline_layout_splits_nrrd_and_dicom(self):
        self.make_pair('Петров Пётр')
        plan = exports.collect(ExportFilters())

        names = self._zip_names(plan, layout=exports.LAYOUT_PIPELINE)

        self.assertIn('nrrd/vladimir/петров_пётр/Segmentation.seg.nrrd', names)
        self.assertIn('dicom/петров_пётр/image.nii.gz', names)

    def test_manifest_is_optional(self):
        self.make_pair('Петров Пётр')
        plan = exports.collect(ExportFilters())

        self.assertNotIn('manifest.csv', self._zip_names(plan))
        self.assertIn('manifest.csv', self._zip_names(plan, with_manifest=True))

    def test_skipped_report_goes_into_archive(self):
        self.make_pair('С парой')
        self.make_pair('Без снимка', with_image=False)
        plan = exports.collect(ExportFilters())

        names = self._zip_names(plan, with_manifest=True)

        self.assertIn('skipped.csv', names)

    def test_archive_content_matches_source(self):
        self.make_pair('Петров Пётр')
        plan = exports.collect(ExportFilters())

        buffer = BytesIO()
        exports.write_zip(plan, buffer)
        buffer.seek(0)
        with zipfile.ZipFile(buffer) as archive:
            content = archive.read('vladimir/петров_пётр/Segmentation.seg.nrrd')

        self.assertEqual(content, b'segmentation-bytes')

    def test_pipeline_layout_does_not_duplicate_image(self):
        """Один снимок — один файл в архиве, даже если разметчиков двое."""
        study_file = self.make_pair('Общий пациент')
        second = User.objects.create_user(
            username='egor', password='pwd', role=User.Roles.ANNOTATOR)
        StageStudyFile.objects.create(
            stage_study=study_file.stage_study,
            annotator=second,
            file=SimpleUploadedFile('Segmentation.seg.nrrd', b'segmentation-bytes'))

        plan = exports.collect(ExportFilters())
        names = self._zip_names(plan, layout=exports.LAYOUT_PIPELINE)

        self.assertEqual(names.count('dicom/общий_пациент/image.nii.gz'), 1)
        self.assertEqual(len([n for n in names if n.endswith('.seg.nrrd')]), 2)

    def test_annotations_only_archive_has_no_images(self):
        """Без снимков в архив уходит только разметка — она весит копейки."""
        self.make_pair('Петров Пётр')
        plan = exports.collect(ExportFilters())

        for layout in (exports.LAYOUT_PAIRED, exports.LAYOUT_PIPELINE):
            names = self._zip_names(plan, layout=layout, with_images=False)
            self.assertFalse([n for n in names if n.endswith('.nii.gz')], layout)
            self.assertEqual(len([n for n in names if n.endswith('.seg.nrrd')]), 1)

    def test_archive_size_without_images_counts_only_annotations(self):
        self.make_pair('Петров Пётр')
        plan = exports.collect(ExportFilters())

        self.assertEqual(
            plan.archive_bytes(with_images=False), len(b'segmentation-bytes'))
        self.assertEqual(
            plan.archive_bytes(), len(b'segmentation-bytes') + len(b'image-bytes'))

    def test_path_traversal_in_title_is_neutralized(self):
        """Название снимка приходит от пользователя — из архива оно не должно выпускать."""
        self.make_pair('../../etc/passwd')
        plan = exports.collect(ExportFilters())

        names = self._zip_names(plan)

        self.assertFalse(any(name.startswith('/') or '..' in name for name in names))


class ExportViewTests(ExportTestCase):

    def test_page_is_closed_for_annotator(self):
        self.client.force_login(self.annotator)
        response = self.client.get(reverse('export_page'))
        self.assertEqual(response.status_code, 403)

    def test_page_opens_for_expert(self):
        self.make_pair('Петров Пётр', uploaded_on=timezone.localdate())
        self.client.force_login(self.expert)

        response = self.client.get(reverse('export_page'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['plan'].pairs_count, 1)

    def test_download_returns_zip(self):
        self.make_pair('Петров Пётр', uploaded_on=date(2026, 3, 10))
        self.client.force_login(self.expert)

        response = self.client.post(reverse('export_download'), {
            'date_from': '2026-03-01',
            'date_to': '2026-03-31',
            'seg_nrrd_only': 'on',
            'layout': exports.LAYOUT_PAIRED})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        payload = b''.join(response.streaming_content)
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            self.assertIn('vladimir/петров_пётр/Segmentation.seg.nrrd', archive.namelist())

    @override_settings(EXPORT_MAX_TOTAL_BYTES=1)
    def test_download_has_no_size_limit(self):
        """Лимита на размер нет: старая настройка больше ни на что не влияет."""
        self.make_pair('Петров Пётр', uploaded_on=date(2026, 3, 10))
        self.client.force_login(self.expert)

        response = self.client.post(reverse('export_download'), {
            'date_from': '2026-03-01',
            'date_to': '2026-03-31',
            'seg_nrrd_only': 'on',
            'layout': exports.LAYOUT_PAIRED})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.streaming)
        self.assertNotIn('Content-Length', response)
        self.assertEqual(response['X-Accel-Buffering'], 'no')
        self.assertIn('attachment; filename="annotations_20260301-20260331_',
                      response['Content-Disposition'])
        payload = b''.join(response.streaming_content)
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(
                archive.read('vladimir/петров_пётр/image.nii.gz'), b'image-bytes')

    def test_preview_does_not_block_big_export(self):
        """Кнопка скачивания не блокируется, сколько бы ни весил архив."""
        self.make_pair('Петров Пётр', uploaded_on=date(2026, 3, 10))
        self.client.force_login(self.expert)

        with mock.patch.object(exports.ExportPlan, 'archive_bytes', return_value=500 * 1024 ** 3):
            response = self.client.get(reverse('export_page'), {
                'date_from': '2026-03-01', 'date_to': '2026-03-31'})
        html = response.content.decode()

        self.assertIn('500.0 ГБ', html)
        self.assertNotIn('лимит', html)
        self.assertNotRegex(html, r'<button type="submit" class="btn btn-primary"\s+disabled')

    def test_download_annotations_only(self):
        self.make_pair('Петров Пётр', uploaded_on=date(2026, 3, 10))
        self.client.force_login(self.expert)

        response = self.client.post(reverse('export_download'), {
            'date_from': '2026-03-01',
            'date_to': '2026-03-31',
            'seg_nrrd_only': 'on',
            'annotations_only': 'on',
            'layout': exports.LAYOUT_PAIRED})

        payload = b''.join(response.streaming_content)
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            self.assertEqual(
                archive.namelist(), ['vladimir/петров_пётр/Segmentation.seg.nrrd'])

    def test_download_without_pairs_shows_message(self):
        self.make_pair('Петров Пётр', uploaded_on=date(2026, 3, 10))
        self.client.force_login(self.expert)

        response = self.client.post(reverse('export_download'), {
            'date_from': '2026-01-01',
            'date_to': '2026-01-31'})

        self.assertEqual(response.status_code, 200)
        self.assertIn('нет ни одной полной пары', response.context['error'])

    def test_reversed_period_is_rejected(self):
        self.client.force_login(self.expert)

        response = self.client.get(reverse('export_page'), {
            'date_from': '2026-03-31', 'date_to': '2026-03-01'})

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context['plan'])
        self.assertTrue(response.context['form'].errors)

    def test_filters_survive_to_download_form(self):
        """Кнопка «Скачать ZIP» уносит с собой те же фильтры, что и предпросмотр."""
        self.make_pair('Петров Пётр', uploaded_on=date(2026, 3, 10))
        self.client.force_login(self.expert)

        response = self.client.get(reverse('export_page'), {
            'date_from': '2026-03-01',
            'date_to': '2026-03-31',
            'statuses': [StageStudyFile.FileStatus.UPLOADED],
            'seg_nrrd_only': 'on',
            'layout': exports.LAYOUT_PIPELINE})
        html = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertIn('name="date_from" value="2026-03-01"', html)
        self.assertIn('name="date_to" value="2026-03-31"', html)
        self.assertIn('name="statuses" value="UPLOADED"', html)
        self.assertIn(f'name="layout" value="{exports.LAYOUT_PIPELINE}"', html)

    def test_annotations_only_survives_to_download_form(self):
        self.make_pair('Петров Пётр', uploaded_on=date(2026, 3, 10))
        self.client.force_login(self.expert)

        response = self.client.get(reverse('export_page'), {
            'date_from': '2026-03-01',
            'date_to': '2026-03-31',
            'annotations_only': 'on'})

        self.assertIn('type="hidden" name="annotations_only" value="on"',
                      response.content.decode())

    def test_download_is_post_only(self):
        self.client.force_login(self.expert)
        response = self.client.get(reverse('export_download'))
        self.assertEqual(response.status_code, 405)