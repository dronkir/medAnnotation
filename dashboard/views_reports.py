"""Отчёты по этапам разметки.

Страница собирается из JSON, который готовит `pipeline/build_stage2_report.py`.
Код и шаблон при обновлении данных не трогаются: достаточно положить новый
JSON на сервер, перезапуск не нужен.
"""

import json
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import timezone

from users.models import User
from users.permissions import role_required

STAGE2_REPORT_FILENAME = 'stage2_report.json'


def _reports_dir() -> Path:
    """Директория с JSON-данными отчётов (`REPORTS_DATA_DIR` в settings)."""
    return Path(getattr(settings, 'REPORTS_DATA_DIR', settings.BASE_DIR / 'reports_data'))


@login_required
# В отчёте ФИО пациентов и сравнение разметчиков между собой,
# поэтому разметчикам он не показывается.
@role_required(User.Roles.EXPERT, User.Roles.ADMIN)
def stage2_report(request):
    filepath = _reports_dir() / STAGE2_REPORT_FILENAME

    if not filepath.is_file():
        return render(request, 'dashboard/report_missing.html', {
            'filename': STAGE2_REPORT_FILENAME,
        }, status=404)

    with filepath.open(encoding='utf-8') as f:
        report = json.load(f)

    built_at = datetime.fromtimestamp(filepath.stat().st_mtime, tz=timezone.get_current_timezone())

    return render(request, 'dashboard/stage2_report.html', {
        'report': report,
        'built_at': built_at,
    })
