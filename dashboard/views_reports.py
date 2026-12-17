"""Отчёты по этапам разметки.

Страницы собираются из JSON, которые готовят скрипты пайплайна:
- `pipeline/build_stage2_report.py` — отчёт по 2-му этапу;
- `pipeline/4_analyze_consistency.py` — согласованность разметчиков (IoU).

Код и шаблоны при обновлении данных не трогаются: достаточно положить новый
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
CONSISTENCY_REPORT_FILENAME = 'consistency_report.json'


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
            'script': 'pipeline/build_stage2_report.py',
        }, status=404)

    with filepath.open(encoding='utf-8') as f:
        report = json.load(f)

    built_at = datetime.fromtimestamp(filepath.stat().st_mtime, tz=timezone.get_current_timezone())

    return render(request, 'dashboard/stage2_report.html', {
        'report': report,
        'built_at': built_at,
    })


def _pct(value):
    """Доля 0..1 в проценты с одним знаком; None остаётся None."""
    return None if value is None else round(100.0 * value, 1)


@login_required
# Как и в отчёте по 2-му этапу: ФИО пациентов и сравнение разметчиков.
@role_required(User.Roles.EXPERT, User.Roles.ADMIN)
def consistency_report(request):
    """Согласованность разметчиков: общий и попарный IoU по снимкам."""
    filepath = _reports_dir() / CONSISTENCY_REPORT_FILENAME

    if not filepath.is_file():
        return render(request, 'dashboard/report_missing.html', {
            'filename': CONSISTENCY_REPORT_FILENAME,
            'script': 'pipeline/4_analyze_consistency.py',
        }, status=404)

    with filepath.open(encoding='utf-8') as f:
        report = json.load(f)

    patients = report.get('patients', [])
    for patient in patients:
        patient['min_iou_pct'] = _pct(patient.get('min_iou'))
        patient['iou_foreground_pct'] = _pct(patient.get('iou_foreground'))
        for seg in patient.get('segments', []):
            seg['iou_pct'] = _pct(seg.get('iou'))
            seg['worst_pair_iou_pct'] = _pct(seg.get('worst_pair_iou'))
    for seg in report.get('segments', []):
        seg['mean_iou_pct'] = _pct(seg.get('mean_iou'))
        seg['min_iou_pct'] = _pct(seg.get('min_iou'))
    for pair in report.get('pairs', []):
        pair['mean_iou_pct'] = _pct(pair.get('mean_iou_foreground'))

    only_low = request.GET.get('low') == '1'
    low_patients = [p for p in patients if p.get('low_count')]
    built_at = datetime.fromtimestamp(filepath.stat().st_mtime, tz=timezone.get_current_timezone())

    return render(request, 'dashboard/consistency_report.html', {
        'report': report,
        'patients': low_patients if only_low else patients,
        'patients_total': len(patients),
        'low_total': len(low_patients),
        'only_low': only_low,
        'warn_iou_pct': _pct(report.get('warn_iou')),
        'built_at': built_at,
    })
