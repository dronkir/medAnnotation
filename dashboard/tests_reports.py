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
