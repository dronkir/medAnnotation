"""Management-команда: убирает браузерные номера ` (N)` из имён загруженных файлов.

Кладите файл как `studies/management/commands/fix_numbered_filenames.py`.

Зачем: разметчик скачивает свой файл, браузер сохраняет его как
`Segmentation.seg (17).nrrd`, и тот же файл уезжает обратно на сервер.
Номер встаёт внутрь составного расширения, и `.seg.nrrd` перестаёт
распознаваться — выгрузка с галочкой «Только .seg.nrrd» такой файл
отбрасывает, а пайплайн его не находит.

Команда переименовывает файлы в хранилище и обновляет пути в БД:

    Segmentation.seg (17).nrrd          → Segmentation.seg.nrrd
    Segmentation.seg (17)_AbC1234.nrrd  → Segmentation_AbC1234.seg.nrrd
    Segmentation (3).seg.nrrd           → Segmentation.seg.nrrd

Если новое имя уже занято, Django подберёт свободное
(`Segmentation_xY12abc.seg.nrrd`), чужой файл не перезаписывается.
Одну и ту же запись в хранилище могут разделять несколько строк БД —
файл переносится один раз, ссылки обновляются у всех.

Без `--confirm` только показывает, что будет сделано:

    python manage.py fix_numbered_filenames
    python manage.py fix_numbered_filenames --confirm

С `--confirm` рядом пишется CSV «было → стало» для отката.
"""

import csv
import os
import re
from collections import defaultdict
from datetime import datetime

from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand
from django.db import transaction

from studies.models import StageStudyFile, Study

# Номер, который браузер дописывает к повторно скачанному файлу: ` (17)`.
BROWSER_NUMBER = re.compile(r' \(\d+\)')

# `.seg`, затем, возможно, хвост Django `_AbC1234`, затем `.nrrd` — расширение,
# разорванное номером. Собираем его обратно, хвост ставим перед `.seg.nrrd`.
BROKEN_SEG_NRRD = re.compile(r'^(?P<stem>.*)\.seg(?P<tail>_[A-Za-z0-9]+)?\.nrrd$', re.IGNORECASE)

# Какие поля проверяем: (модель, имя FileField).
FIELDS = (
    (StageStudyFile, 'file'),
    (Study, 'source_file'),
)


def fixed_name(name: str) -> str:
    """Имя файла без браузерного номера и с целым `.seg.nrrd`.

    Аргументы:
        name: Путь файла в хранилище (`FieldFile.name`).

    Возвращает:
        Исправленный путь; совпадает с исходным, если чинить нечего.
    """
    head, _, base = name.rpartition('/')
    if not BROWSER_NUMBER.search(base):
        return name
    base = BROWSER_NUMBER.sub('', base)
    match = BROKEN_SEG_NRRD.match(base)
    if match and not base.lower().endswith('.seg.nrrd'):
        base = f"{match['stem']}{match['tail'] or ''}.seg.nrrd"
    return f'{head}/{base}' if head else base


def _move(storage, old: str, new: str) -> None:
    """Переносит файл внутри хранилища, не читая его в память, где это возможно."""
    try:
        old_path, new_path = storage.path(old), storage.path(new)
    except NotImplementedError:
        with storage.open(old, 'rb') as source:
            storage.save(new, source)
        storage.delete(old)
        return
    os.makedirs(os.path.dirname(new_path), exist_ok=True)
    os.rename(old_path, new_path)


class Command(BaseCommand):
    help = 'Убирает браузерные номера « (N)» из имён загруженных файлов и чинит .seg.nrrd.'

    def add_arguments(self, parser):
        parser.add_argument('--confirm', action='store_true',
                            help='Переименовать. Без флага — только отчёт.')
        parser.add_argument('--log', default=None,
                            help='Куда записать CSV «было → стало» '
                                 '(по умолчанию fix_numbered_filenames_<дата>.csv).')

    def handle(self, *args, **opts):
        storage = default_storage
        confirm = opts['confirm']

        # (модель, поле, старое имя) → id записей. Один файл бывает у многих строк.
        plan = defaultdict(list)
        for model, field in FIELDS:
            rows = (model.objects
                    .filter(**{f'{field}__regex': r' \([0-9]+\)'})
                    .values_list('pk', field))
            for pk, name in rows:
                if name and fixed_name(name) != name:
                    plan[(model, field, name)].append(pk)

        mode = 'ПЕРЕИМЕНОВАНИЕ' if confirm else 'Проверка (ничего не изменено)'
        self.stdout.write(self.style.MIGRATE_HEADING(mode))

        moves, skipped = [], []
        reserved = set()
        for (model, field, old), pks in sorted(plan.items(), key=lambda item: item[0][2]):
            new = fixed_name(old)
            if not storage.exists(old):
                skipped.append((old, len(pks), 'файла нет в хранилище'))
                continue
            if storage.exists(new) or new in reserved:
                new = storage.get_available_name(new)
            reserved.add(new)
            moves.append((model, field, old, new, pks))

        for model, field, old, new, pks in moves:
            self.stdout.write(f'  {old}\n    → {new}   (записей: {len(pks)}, {model.__name__}.{field})')
        for old, count, reason in skipped:
            self.stdout.write(self.style.WARNING(f'  ПРОПУСК {old} (записей: {count}): {reason}'))

        total_rows = sum(len(pks) for *_, pks in moves)
        self.stdout.write(
            f'Файлов к переименованию: {len(moves)} (записей в БД: {total_rows}), '
            f'пропущено: {len(skipped)}')

        if not confirm:
            if moves:
                self.stdout.write('Для переименования повторите команду с --confirm.')
            return
        if not moves:
            return

        log_path = opts['log'] or datetime.now().strftime('fix_numbered_filenames_%Y%m%d_%H%M%S.csv')
        done = failed = 0
        with open(log_path, 'w', newline='', encoding='utf-8-sig') as fh:
            writer = csv.writer(fh, delimiter=';')
            writer.writerow(['Таблица', 'Поле', 'ID записей', 'Было', 'Стало', 'Результат'])
            for model, field, old, new, pks in moves:
                ids = ','.join(map(str, pks))
                try:
                    # Сначала файл, потом БД. Если упадёт БД — возвращаем файл на место.
                    _move(storage, old, new)
                    try:
                        with transaction.atomic():
                            model.objects.filter(pk__in=pks, **{field: old}).update(**{field: new})
                    except Exception:
                        _move(storage, new, old)
                        raise
                except Exception as exc:  # noqa: BLE001 — один файл не должен ронять всю пачку
                    failed += 1
                    writer.writerow([model._meta.db_table, field, ids, old, new, f'ошибка: {exc}'])
                    self.stdout.write(self.style.ERROR(f'  ОШИБКА {old}: {exc}'))
                    continue
                done += 1
                writer.writerow([model._meta.db_table, field, ids, old, new, 'ok'])

        self.stdout.write(self.style.SUCCESS(f'Переименовано файлов: {done}, с ошибками: {failed}'))
        self.stdout.write(f'Журнал для отката: {log_path}')
