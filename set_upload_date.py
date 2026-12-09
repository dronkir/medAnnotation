"""Ставит дату загрузки файлам, которые только что загрузил import_annotations.

Запуск на сервере из папки проекта:

    # посмотреть, что изменится
    DRY_RUN=1 REPORT=import_annotations_XXXX.csv .venv/bin/python manage.py shell < set_upload_date.py
    # применить
    REPORT=import_annotations_XXXX.csv .venv/bin/python manage.py shell < set_upload_date.py

REPORT — CSV-отчёт той самой команды import_annotations (без --dry-run).
Берутся только строки CREATE/REPLACE без ошибки; у каждой задачи и разметчика
меняется дата у самого свежего файла — того, что создал импорт.
Дата задаётся переменной UPLOAD_DATE (по умолчанию 2026-11-19 12:00 по Москве).
Через queryset.update(), потому что у поля uploaded_at стоит auto_now_add.
"""
import csv
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from studies.models import StageStudyFile

report = os.environ['REPORT']
dry_run = os.environ.get('DRY_RUN') == '1'
when = datetime.fromisoformat(os.environ.get('UPLOAD_DATE', '2026-11-19T12:00')).replace(
    tzinfo=ZoneInfo('Europe/Moscow'))

changed = skipped = 0
with open(report, encoding='utf-8-sig') as fh:
    for row in csv.DictReader(fh, delimiter=';'):
        if row['action'] not in ('CREATE', 'REPLACE') or row['result'].startswith('ошибка'):
            continue
        f = (StageStudyFile.objects
             .filter(stage_study_id=int(row['stage_study_id']),
                     annotator__username__iexact=row['annotator_dir'])
             .order_by('-uploaded_at', '-pk').first())
        if f is None:
            print(f'  нет файла: {row["annotator_dir"]} / {row["study_title"]}')
            skipped += 1
            continue
        print(f'  {row["annotator_dir"]:10s} {row["study_title"][:50]:50s} '
              f'{f.uploaded_at:%Y-%m-%d %H:%M} -> {when:%Y-%m-%d %H:%M}')
        if not dry_run:
            StageStudyFile.objects.filter(pk=f.pk).update(uploaded_at=when)
        changed += 1

print(f'{"будет изменено" if dry_run else "изменено"}: {changed}, не найдено: {skipped}')
