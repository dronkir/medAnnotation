"""Имена файлов при скачивании разметки и снимка.

Раньше браузер получал имя файла с диска, у всех разметок одинаковое
(`Segmentation.seg.nrrd`), и при скачивании подряд нумеровал их сам:
`Segmentation.seg (17).nrrd`.
"""

from urllib.parse import unquote

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from studies.models import StageStudyFile
from studies.tests_export import ExportTestCase

User = get_user_model()


def _filename(response):
    header = response['Content-Disposition']
    marker = "filename*=UTF-8''"
    assert marker in header, header
    return unquote(header.split(marker, 1)[1])


class DownloadNameTests(ExportTestCase):

    def test_annotation_name_has_patient_annotator_and_id(self):
        study_file = self.make_pair('Иванов Иван 1990.01.01-20250621T145602Z-1-001')
        self.client.force_login(self.expert)

        response = self.client.get(reverse('download_file', args=[study_file.pk]))

        self.assertEqual(
            _filename(response),
            f'иванов_иван_1990_01_01_vladimir_{study_file.pk}.seg.nrrd')

    def test_two_annotations_of_same_study_get_different_names(self):
        study_file = self.make_pair('Общий пациент')
        second = StageStudyFile.objects.create(
            stage_study=study_file.stage_study,
            annotator=User.objects.create_user(
                username='egor', password='pwd', role=User.Roles.ANNOTATOR),
            file=SimpleUploadedFile('Segmentation.seg.nrrd', b'x'))
        self.client.force_login(self.expert)

        names = {
            _filename(self.client.get(reverse('download_file', args=[pk])))
            for pk in (study_file.pk, second.pk)}

        self.assertEqual(len(names), 2)
        self.assertTrue(all(name.endswith('.seg.nrrd') for name in names))

    def test_storage_path_is_still_the_real_file(self):
        study_file = self.make_pair('Петров Пётр')
        self.client.force_login(self.expert)

        response = self.client.get(reverse('download_file', args=[study_file.pk]))

        self.assertTrue(response['X-Accel-Redirect'].endswith(
            study_file.file.name.split('/')[-1]))

    def test_source_name_is_patient_with_original_suffix(self):
        study_file = self.make_pair('Петров Пётр')
        self.client.force_login(self.expert)

        response = self.client.get(reverse(
            'download_source', args=[study_file.stage_study.study_id]))

        self.assertEqual(_filename(response), 'петров_пётр.nii.gz')

    def test_title_cannot_inject_path(self):
        study_file = self.make_pair('../../etc/passwd')
        self.client.force_login(self.expert)

        name = _filename(self.client.get(
            reverse('download_file', args=[study_file.pk])))

        self.assertNotIn('/', name)
        self.assertNotIn('\\', name)
