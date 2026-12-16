"""Тесты страницы отчёта по 2-му этапу."""

import json
import re
import tempfile
from pathlib import Path

from django.test import TestCase, override_settings
from django.urls import reverse

from users.models import User

SAMPLE = {
    'patients': [{'fio': 'Иванов Иван Иванович', 'batch': 1,
                  'teeth': {'crown': ['11'], 'pin': [], 'implant': ['36']},
                  'anns': ['Егор'], 'n_ann': 1}],
    'diffs': [],
    'ann': {'Егор': {'total': 1, 'in_ref': 1, 'unmatched': []}},
    'cover': {'1': 1},
    'pair': {},
}


def _embedded_json(body):
    """Достаёт данные, которые шаблон положил в <script id="report-data">."""
    match = re.search(r'<script id="report-data" type="application/json">(.*?)</script>', body, re.S)
    assert match, 'на странице нет блока report-data'
    return json.loads(match.group(1))


class Stage2ReportTests(TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.override = override_settings(REPORTS_DATA_DIR=self.dir)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.url = reverse('stage2_report')

    def _user(self, role):
        return User.objects.create_user(username=f'u_{role}', password='x', role=role)

    def _write_sample(self):
        (self.dir / 'stage2_report.json').write_text(json.dumps(SAMPLE, ensure_ascii=False), encoding='utf-8')

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn('login', response['Location'])

    def test_annotator_is_forbidden(self):
        self._write_sample()
        self.client.force_login(self._user(User.Roles.ANNOTATOR))
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_expert_sees_report_with_data(self):
        self._write_sample()
        self.client.force_login(self._user(User.Roles.EXPERT))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        data = _embedded_json(body)
        self.assertEqual(data['patients'][0]['fio'], 'Иванов Иван Иванович')
        self.assertIn('по 1 пациентам', body)

    def test_admin_allowed(self):
        self._write_sample()
        self.client.force_login(self._user(User.Roles.ADMIN))
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_missing_json_gives_clear_404(self):
        self.client.force_login(self._user(User.Roles.EXPERT))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 404)
        self.assertIn('stage2_report.json', response.content.decode())

    def test_fio_cannot_break_out_of_script_tag(self):
        """json_script экранирует '<', поэтому ФИО не может закрыть <script>."""
        data = dict(SAMPLE, patients=[dict(SAMPLE['patients'][0], fio='</script><b>x')])
        (self.dir / 'stage2_report.json').write_text(json.dumps(data), encoding='utf-8')
        self.client.force_login(self._user(User.Roles.EXPERT))
        body = self.client.get(self.url).content.decode()
        self.assertNotIn('</script><b>x', body)
        self.assertEqual(_embedded_json(body)['patients'][0]['fio'], '</script><b>x')


CONSISTENCY_SAMPLE = {
    'version': 1,
    'created_at': '2026-12-16T10:00:00',
    'source': '/data/seg3d',
    'warn_iou': 0.5,
    'patients': [
        {'patient': 'petrov_petr', 'markers': ['Анна', 'Борис'], 'iou_foreground': 0.4,
         'min_iou': 0.3333, 'low_count': 1,
         'segments': [{'seg': 'implant', 'iou': 0.3333, 'marked_by': ['Анна', 'Борис'], 'missed_by': [],
                       'worst_pair': ['Анна', 'Борис'], 'worst_pair_iou': 0.3333, 'low': True}]},
        {'patient': 'sidorov_ivan', 'markers': ['Анна', 'Борис'], 'iou_foreground': 0.9,
         'min_iou': 0.9, 'low_count': 0,
         'segments': [{'seg': 'koronka', 'iou': 0.9, 'marked_by': ['Анна', 'Борис'], 'missed_by': [],
                       'worst_pair': ['Анна', 'Борис'], 'worst_pair_iou': 0.9, 'low': False}]},
    ],
    'segments': [{'seg': 'implant', 'patients': 1, 'mean_iou': 0.3333, 'min_iou': 0.3333,
                  'low_count': 1, 'one_sided': 0}],
    'pairs': [{'a': 'Анна', 'b': 'Борис', 'patients': 2, 'mean_iou_foreground': 0.65}],
    'skipped': [{'patient_key': 'solo', 'marker_id': 'Анна', 'reason': 'один разметчик', 'detail': ''}],
}


class ConsistencyReportTests(TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.override = override_settings(REPORTS_DATA_DIR=self.dir)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.url = reverse('consistency_report')

    def _user(self, role):
        return User.objects.create_user(username=f'u_{role}', password='x', role=role)

    def _write(self, data=CONSISTENCY_SAMPLE):
        (self.dir / 'consistency_report.json').write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn('login', response['Location'])

    def test_annotator_is_forbidden(self):
        self._write()
        self.client.force_login(self._user(User.Roles.ANNOTATOR))
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_missing_json_gives_clear_404(self):
        self.client.force_login(self._user(User.Roles.EXPERT))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 404)
        body = response.content.decode()
        self.assertIn('consistency_report.json', body)
        self.assertIn('4_analyze_consistency.py', body)

    def test_expert_sees_patients_segments_and_skipped(self):
        self._write()
        self.client.force_login(self._user(User.Roles.EXPERT))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('petrov_petr', body)
        self.assertIn('sidorov_ivan', body)
        self.assertIn('33,3%', body)
        self.assertIn('один разметчик', body)
        self.assertIn('ниже 50,0%', body)
        self.assertEqual(response.context['low_total'], 1)

    def test_filter_only_low(self):
        self._write()
        self.client.force_login(self._user(User.Roles.ADMIN))
        response = self.client.get(self.url, {'low': '1'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([p['patient'] for p in response.context['patients']], ['petrov_petr'])

    def test_empty_report_renders(self):
        self._write({'warn_iou': 0.5, 'patients': [], 'segments': [], 'pairs': [], 'skipped': []})
        self.client.force_login(self._user(User.Roles.EXPERT))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Нет снимков', response.content.decode())

    def test_names_are_escaped(self):
        data = json.loads(json.dumps(CONSISTENCY_SAMPLE))
        data['patients'][0]['patient'] = '<script>x</script>'
        self._write(data)
        self.client.force_login(self._user(User.Roles.EXPERT))
        body = self.client.get(self.url).content.decode()
        self.assertNotIn('<script>x</script>', body)

    def test_nav_highlights_only_consistency(self):
        self._write()
        self.client.force_login(self._user(User.Roles.EXPERT))
        body = self.client.get(self.url).content.decode()
        self.assertRegex(body, r'href="[^"]*/reports/consistency/" class="nav-link active"')
        self.assertNotRegex(body, r'href="[^"]*/reports/stage2/" class="nav-link active"')
