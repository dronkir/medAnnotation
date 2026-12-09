"""Массовое распределение локальных файлов разметки по задачам этапа.

Логика без привязки к CLI: management-команда `import_annotations`
только разбирает аргументы и печатает итог.

Ожидаемая структура входной директории (та же, что в пайплайне
и в выгрузке `export_annotations`):

    <корень>/<username разметчика>/<пациент>/<...>/Segmentation.seg.nrrd

Работа идёт в два шага:

1. `build_plan()` — обходит директорию и для каждой папки пациента решает,
   что с ней делать: CREATE (новый файл), REPLACE (заменить загруженный)
   или SKIP (с причиной). В базу и хранилище ничего не пишется.
2. `apply_plan()` — выполняет CREATE/REPLACE.

Либо, вместо второго шага, `collect_plan()` — копирует только готовые
к загрузке файлы (CREATE/REPLACE) в чистую папку той же структуры. Так
подготовка делается локально на копии базы, а на сервер заливается
только эта папка (см. `--collect-to` у команды).

Пациент сопоставляется с задачей этапа по `Study.title`: обе строки
приводятся к виду `normalize_text` из пайплайна (нижний регистр, пробелы
и точки → `_`, хвост выгрузки Google Drive `-20250621T145602Z-1-001`
отрезается). Ничего не угадывается: нет точного совпадения — SKIP.
"""

import csv
import fnmatch
import hashlib
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

from django.contrib.auth import get_user_model
from django.core.files import File
from django.db import transaction

from studies.models import Stage, StageStudy, StageStudyFile, StageStudyStatus

# Директории с такими префиксами пропускаются — как в пайплайне.
SKIP_DIRNAME_PREFIXES = ('_del_', '_', 'archive', '.')

DEFAULT_PATTERN = '*.seg.nrrd'


class Action:
    CREATE = 'CREATE'
    REPLACE = 'REPLACE'
    SKIP = 'SKIP'


@dataclass
class PlanItem:
    """Решение по одной папке пациента одного разметчика."""

    annotator_dir: str
    patient_dir: str
    action: str = Action.SKIP
    reason: str = ''
    source_path: str = ''
    study_title: str = ''
    stage_name: str = ''
    stage_study_id: Optional[int] = None
    user_id: Optional[int] = None
    existing_file_id: Optional[int] = None
    existing_status: str = ''
    result: str = ''
    note: str = ''
    collected_path: str = ''
    extra: dict = field(default_factory=dict, repr=False)


def normalize_text(text: str) -> str:
    """Приводит имя к тому же виду, что `functions.normalize_text` пайплайна."""
    text_normalized = text.lower().strip()
    for char in (' ', '.', '-', "'", '"', '«', '»'):
        text_normalized = text_normalized.replace(char, '_')
    text_normalized = re.sub(r'_+', '_', text_normalized)
    text_normalized = re.sub(r'_?-?\d{8}[Tt]\d{6}[Zz].*', '', text_normalized)
    return unicodedata.normalize('NFC', text_normalized.strip('_'))


def _is_skipped(name: str) -> bool:
    return name.startswith(SKIP_DIRNAME_PREFIXES)


def find_annotation_files(patient_dir: Path, pattern: str = DEFAULT_PATTERN) -> list[Path]:
    """Ищет в папке пациента файлы разметки, игнорируя всё лишнее.

    - маска сравнивается без учёта регистра (`Segmentation.SEG.NRRD` тоже подходит);
    - скрытые и служебные файлы (`._Segmentation.seg.nrrd` от macOS, `~$...`)
      не считаются — иначе в папке «окажется» два файла разметки;
    - вложенные папки с префиксами из SKIP_DIRNAME_PREFIXES не обходятся.
    """
    pattern_lower = pattern.lower()
    found = []
    for dirpath, dirnames, filenames in os.walk(patient_dir):
        dirnames[:] = [d for d in dirnames if not _is_skipped(d)]
        for name in filenames:
            if name.startswith(('.', '~')):
                continue
            if fnmatch.fnmatchcase(name.lower(), pattern_lower):
                found.append(Path(dirpath) / name)
    return sorted(found)


def choose_file(files: list[Path], patient_dir: Path,
                pick_newest: bool) -> tuple[Optional[Path], str]:
    """Выбирает один файл разметки, когда в папке пациента их несколько.

    - все копии совпадают байт в байт — это дубль, берётся первая;
    - копии разные и `pick_newest` — берётся изменённая последней
      (rclone сохраняет даты изменения с Google Диска); если самых новых
      несколько с одной датой — выбрать нельзя;
    - иначе — выбрать нельзя.

    Возвращает (выбранный файл или None, пояснение для отчёта).
    """
    rel = lambda f: str(f.relative_to(patient_dir))  # noqa: E731
    names = ', '.join(rel(f) for f in files)

    hashes = set()
    for f in files:
        with f.open('rb') as fh:
            hashes.add(_sha256(fh))
    if len(hashes) == 1:
        return files[0], f'{len(files)} одинаковые копии, взята {rel(files[0])}'

    if not pick_newest:
        return None, f'несколько разных файлов (см. --pick-newest): {names}'

    by_mtime = sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)
    newest = by_mtime[0]
    if by_mtime[1].stat().st_mtime == newest.stat().st_mtime:
        return None, f'несколько разных файлов с одной датой изменения: {names}'
    return newest, f'выбран самый новый из {len(files)}: {rel(newest)} (были: {names})'


def _sha256(fileobj) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: fileobj.read(1024 * 1024), b''):
        digest.update(chunk)
    return digest.hexdigest()


def _same_content(local_path: Path, stored: StageStudyFile) -> bool:
    """True, если в хранилище уже лежит ровно этот файл (сравнение по SHA-256)."""
    try:
        if stored.file.size != local_path.stat().st_size:
            return False
        with stored.file.open('rb') as stored_fh, local_path.open('rb') as local_fh:
            return _sha256(stored_fh) == _sha256(local_fh)
    except (FileNotFoundError, OSError, ValueError):
        return False
    finally:
        try:
            stored.file.close()
        except Exception:  # noqa: BLE001 — закрытие не должно ронять план
            pass


def _as_stages(stage) -> list[Stage]:
    """Принимает один этап или несколько и возвращает список."""
    if isinstance(stage, Stage):
        return [stage]
    return list(stage)


# Хвосты, которые программы просмотра DICOM и выгрузки добавляют к имени папки.
_LOOSE_SUFFIX_RE = re.compile(r'(_nntviewer(&|_amp_)dicom|_dicom)+$')
# Дата снимка в начале имени: «20240522_Бобрецов_…».
_LOOSE_SCAN_DATE_RE = re.compile(r'^\d{8}_')
# Дата рождения в конце: «1981_2_5» или слитно «19871022».
_LOOSE_DATE_RE = re.compile(r'_(\d{4})_(\d{1,2})_(\d{1,2})$')
_LOOSE_DATE_SOLID_RE = re.compile(r'_(\d{4})(\d{2})(\d{2})$')


def loose_key(text: str) -> str:
    """Упрощённый ключ для запасного сопоставления.

    Поверх `normalize_text` отрезает хвосты `_NNTViewer&DICOM` / `_DICOM`,
    дату снимка в начале (`20240522_`) и приводит дату рождения в конце
    к виду `ГГГГ_ММ_ДД`: `1981_2_5` → `1981_02_05`, `19871022` → `1987_10_22`.
    """
    key = normalize_text(text)
    key = _LOOSE_SUFFIX_RE.sub('', key)
    key = _LOOSE_SCAN_DATE_RE.sub('', key)
    key = _LOOSE_DATE_SOLID_RE.sub(r'_\1_\2_\3', key)
    key = _LOOSE_DATE_RE.sub(
        lambda m: f'_{m.group(1)}_{int(m.group(2)):02d}_{int(m.group(3)):02d}', key)
    return key.strip('_')


def _stage_index(stages: list[Stage]) -> tuple[dict, dict]:
    """Индексы «имя снимка → список задач» по всем этапам: точный и упрощённый.

    Больше одной задачи по ключу — неоднозначность: либо снимок с таким именем
    заведён дважды на одном этапе, либо он есть на нескольких этапах.
    """
    exact: dict[str, list[StageStudy]] = {}
    loose: dict[str, list[StageStudy]] = {}
    for ss in (StageStudy.objects.filter(stage__in=stages)
               .select_related('study', 'stage').order_by('stage__order', 'pk')):
        exact.setdefault(normalize_text(ss.study.title), []).append(ss)
        loose.setdefault(loose_key(ss.study.title), []).append(ss)
    return exact, loose


def _ambiguity_reason(key: str, tasks: list[StageStudy]) -> str:
    stage_names = sorted({t.stage.name for t in tasks})
    if len(stage_names) == 1:
        return f'несколько задач этапа «{stage_names[0]}» с именем «{key}»'
    return 'снимок есть на нескольких этапах: ' + '; '.join(stage_names)


def build_plan(
    root: Path,
    stage,
    pattern: str = DEFAULT_PATTERN,
    replace_accepted: bool = False,
    pick_newest: bool = False,
    annotators: Optional[list[str]] = None,
) -> list[PlanItem]:
    """Строит план распределения, ничего не изменяя.

    `stage` — один этап или список этапов. Папка пациента ищется среди задач
    всех переданных этапов; файл уходит в тот этап, где нашёлся снимок.
    """
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f'Директория не найдена: {root}')

    User = get_user_model()
    stages = _as_stages(stage)
    index, loose_index = _stage_index(stages)
    wanted = {a.lower() for a in annotators} if annotators else None

    items: list[PlanItem] = []
    for annotator_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        if _is_skipped(annotator_dir.name):
            continue
        if wanted is not None and annotator_dir.name.lower() not in wanted:
            continue

        users = list(User.objects.filter(username__iexact=annotator_dir.name))
        user = users[0] if len(users) == 1 else None
        if len(users) > 1:
            user_problem = 'несколько пользователей с таким username'
        elif user is None:
            user_problem = 'нет пользователя с таким username'
        elif user.role != User.Roles.ANNOTATOR:
            user_problem = f'пользователь с ролью {user.role}, а не ANNOTATOR'
        else:
            user_problem = ''

        existing = {}
        if user is not None:
            existing = {
                f.stage_study_id: f
                for f in StageStudyFile.objects.filter(
                    annotator=user, stage_study__stage__in=stages)
            }

        for patient_dir in sorted(p for p in annotator_dir.iterdir() if p.is_dir()):
            if _is_skipped(patient_dir.name):
                continue
            item = PlanItem(annotator_dir=annotator_dir.name, patient_dir=patient_dir.name)
            items.append(item)

            if user_problem:
                item.reason = user_problem
                continue
            item.user_id = user.pk

            files = find_annotation_files(patient_dir, pattern)
            if not files:
                item.reason = f'нет файлов {pattern}'
                continue
            if len(files) > 1:
                chosen, note = choose_file(files, patient_dir, pick_newest)
                if chosen is None:
                    item.reason = note
                    continue
                item.note = note
                files = [chosen]
            item.source_path = str(files[0])

            key = normalize_text(patient_dir.name)
            tasks = index.get(key, [])
            match_note = ''
            if not tasks:
                lkey = loose_key(patient_dir.name)
                tasks = loose_index.get(lkey, [])
                if tasks:
                    key = lkey
                    match_note = f'сопоставлено по упрощённому имени «{lkey}»'
            if not tasks:
                item.reason = f'нет задачи этапа для «{key}»'
                continue
            if len(tasks) > 1:
                item.reason = _ambiguity_reason(key, tasks)
                continue
            ss = tasks[0]
            item.stage_study_id = ss.pk
            item.study_title = ss.study.title
            item.stage_name = ss.stage.name
            if match_note:
                item.note = '; '.join(filter(None, [item.note, match_note]))

            current = existing.get(ss.pk)
            if current is None:
                item.action = Action.CREATE
                continue

            item.existing_file_id = current.pk
            item.existing_status = current.status
            if current.status == StageStudyFile.FileStatus.ACCEPTED and not replace_accepted:
                item.reason = 'файл уже принят экспертом (см. --replace-accepted)'
            elif _same_content(files[0], current):
                item.reason = 'уже загружен идентичный файл'
            else:
                item.action = Action.REPLACE

    # Несколько папок одного разметчика легли на одну задачу.
    # Те же правила, что для файлов внутри папки: одинаковые — берём одну,
    # разные — самую новую при pick_newest, иначе пропускаем все.
    seen: dict[tuple, list[PlanItem]] = {}
    for item in items:
        if item.action != Action.SKIP:
            seen.setdefault((item.user_id, item.stage_study_id), []).append(item)
    for group in seen.values():
        if len(group) > 1:
            _resolve_folder_group(group, pick_newest)

    return items


def _resolve_folder_group(group: list[PlanItem], pick_newest: bool) -> None:
    names = ', '.join(i.patient_dir for i in group)
    sources = [Path(i.source_path) for i in group]

    hashes = set()
    for f in sources:
        with f.open('rb') as fh:
            hashes.add(_sha256(fh))

    winner = None
    if len(hashes) == 1:
        winner = group[0]
        why = 'одинаковые файлы'
    elif pick_newest:
        ordered = sorted(group, key=lambda i: Path(i.source_path).stat().st_mtime, reverse=True)
        if Path(ordered[0].source_path).stat().st_mtime != Path(ordered[1].source_path).stat().st_mtime:
            winner = ordered[0]
            why = 'выбрана папка с самым новым файлом'

    for item in group:
        if item is winner:
            item.note = '; '.join(filter(None, [
                item.note, f'{len(group)} папки на одну задачу, {why}: {names}']))
            continue
        item.action = Action.SKIP
        item.reason = (f'дубль папки {winner.patient_dir}' if winner
                       else f'несколько папок на одну задачу (см. --pick-newest): {names}')


def _apply_one(item: PlanItem, advance_status: bool) -> None:
    source = Path(item.source_path)
    written: list = []  # (storage, name) записанного файла — убрать, если БД откатилась

    try:
        _apply_in_transaction(item, advance_status, source, written)
    except Exception:
        for storage, name in written:
            storage.delete(name)
        raise
    item.result = 'ok'


def _apply_in_transaction(item, advance_status, source, written) -> None:
    old_name = None
    with transaction.atomic():
        ss = StageStudy.objects.select_for_update().get(pk=item.stage_study_id)
        if item.action == Action.CREATE:
            study_file = StageStudyFile(
                stage_study=ss,
                annotator_id=item.user_id,
                status=StageStudyFile.FileStatus.UPLOADED,
            )
        else:
            study_file = StageStudyFile.objects.select_for_update().get(pk=item.existing_file_id)
            old_name = study_file.file.name
            study_file.status = StageStudyFile.FileStatus.UPLOADED
            study_file.review_comment = ''

        with source.open('rb') as fh:
            # save=False: запись в БД одна, внутри транзакции.
            study_file.file.save(source.name, File(fh), save=False)
        written.append((study_file.file.storage, study_file.file.name))
        study_file.save()

        if advance_status and ss.status == StageStudyStatus.NEW:
            ss.status = StageStudyStatus.IN_PROGRESS
            ss.save(update_fields=['status'])

        new_name = study_file.file.name
        storage = study_file.file.storage

        if old_name and old_name != new_name:
            transaction.on_commit(lambda: storage.delete(old_name))


def apply_plan(items: list[PlanItem], advance_status: bool = True) -> list[PlanItem]:
    """Выполняет CREATE/REPLACE. Ошибка по одной папке не останавливает остальные."""
    for item in items:
        if item.action == Action.SKIP:
            continue
        try:
            _apply_one(item, advance_status)
        except Exception as exc:  # noqa: BLE001 — фиксируем в отчёте и идём дальше
            item.result = f'ошибка: {exc}'
    return items


def collect_plan(items: list[PlanItem], dest: Path) -> int:
    """Копирует готовые к загрузке файлы в чистую папку.

    Структура результата — та же, что ждёт `build_plan()`:

        <dest>/<username>/<нормализованное имя пациента>/<имя файла>

    Берутся только CREATE/REPLACE: пропущенные папки (нет задачи, нет
    пользователя, несколько файлов…) и всё лишнее внутри папок не копируются.
    Имя пациента записывается в нормализованном виде — оно гарантированно
    совпадёт с задачей при повторном сопоставлении на сервере.

    `dest` не должна существовать или должна быть пустой, чтобы в заливку
    не подмешались остатки прошлого сбора.

    Возвращает суммарный размер скопированных файлов в байтах.
    """
    dest = Path(dest)
    if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        raise FileExistsError(f'Папка для сбора не пуста: {dest}')
    dest.mkdir(parents=True, exist_ok=True)

    total = 0
    for item in items:
        if item.action == Action.SKIP:
            continue
        source = Path(item.source_path)
        target = dest / item.annotator_dir / normalize_text(item.patient_dir) / source.name
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            size = source.stat().st_size
            if target.stat().st_size != size:
                raise OSError('размер копии не совпадает с исходным файлом')
        except OSError as exc:
            item.result = f'ошибка копирования: {exc}'
            continue
        item.collected_path = str(target.relative_to(dest))
        item.result = 'собран'
        total += size

    # План кладётся рядом: файл в корне сбор при импорте не мешает
    # (обходятся только папки), зато на сервере видно, откуда что взялось.
    write_report(items, dest / '_plan.csv')
    return total


REPORT_FIELDS = [
    'annotator_dir', 'patient_dir', 'action', 'reason', 'result',
    'stage_name', 'study_title', 'stage_study_id', 'existing_status', 'collected_path',
    'source_path',
]


def write_report(items: list[PlanItem], path: Path) -> None:
    """CSV-отчёт в UTF-8 с BOM, чтобы Excel открывал кириллицу без танцев."""
    with Path(path).open('w', newline='', encoding='utf-8-sig') as fh:
        writer = csv.DictWriter(fh, fieldnames=REPORT_FIELDS, delimiter=';',
                                extrasaction='ignore')
        writer.writeheader()
        for item in items:
            writer.writerow(asdict(item))