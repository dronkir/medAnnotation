"""Заполнение матриц экспертов по таблицам ответов врачей.

Логика без привязки к CLI: management-команда `import_expert_marks` только
разбирает аргументы и печатает итог.

Откуда берутся данные
---------------------

Таблицы ответов врачей («Проверка разметки*.xlsx») устроены блоками:

    |  ФИО пациента  |          | 11 | 12 | ... | 47 |
    |                | Коронка  | Да |    |     |    |
    |                | Штифт    |    |    |     | Да |
    |                | Имплант  |    |    |     |    |

Первая строка листа — номера зубов, первый столбец — ФИО, второй — название
диагноза. Значение «да» (в любом регистре) означает, что диагноз есть на зубе.
Читаются все листы всех переданных файлов. Пустые блоки-заготовки в конце
листа (без ФИО и без отметок) пропускаются; блок с отметками, но без ФИО —
ошибка, он попадает в отчёт и не загружается.

Как пациент находится на сайте
------------------------------

Врачи пишут ФИО по-русски и без дат, а снимки на сайте называются по папкам
(`abdulova_aida_mukailovna_2002_11_29`, `20240522_Бобрецов_…_1977_09_20`).
Связь берётся из реестра снимков («Реестр снимков Интан.xlsx»): со всех
листов, где есть столбцы «Исходный» и «Преобразованный (как в ответах врача)».

Для каждой задачи выбранных этапов:

1. `normalize_text(Study.title)` ищется среди «Исходный» реестра;
2. не нашлось — то же по `loose_key` (без даты снимка, хвостов DICOM и т. п.);
3. не нашлось — ФИО из названия снимка без дат сравнивается с ФИО врачей
   напрямую (снимки, которые в реестр не попали, но названы по-русски).

Ничего не угадывается. Если у ФИО в реестре несколько разных снимков
(Бобрецов: 20240522 и 20250205), неизвестно, какой из них смотрел врач, —
задача пропускается (см. `all_scans`).

Что пишется в базу
------------------

`ToothDiagnosisMark` выбранного эксперта с `is_present=True` на каждую
отметку «да» и запись `ToothDiagnosisMarkHistory` — так же, как при клике
в матрице. Задача, где у этого эксперта уже есть отметки, по умолчанию не
трогается; с `replace=True` его матрица приводится к ответу врача (лишние
отметки снимаются через UPDATE на False, история пишется).

Работа в два шага, как у `imports.py`: `build_plan()` ничего не меняет,
`apply_plan()` выполняет.
"""

import csv
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from django.db import transaction

from diagnoses.models import Diagnosis, ToothDiagnosisMark, ToothDiagnosisMarkHistory
from studies.imports import loose_key, normalize_text
from studies.models import Stage, StageStudy

REGISTRY_SOURCE_COL = 'Исходный'
REGISTRY_FIO_COL = 'Преобразованный (как в ответах врача)'

# Номера зубов, которые допускает матрица на сайте.
VALID_TEETH = frozenset(
    [18, 17, 16, 15, 14, 13, 12, 11, 21, 22, 23, 24, 25, 26, 27, 28,
     48, 47, 46, 45, 44, 43, 42, 41, 31, 32, 33, 34, 35, 36, 37, 38])

YES_VALUES = {'да', 'yes', '1', '+', 'x', 'х'}

_BIRTH_DATE_TAIL_RE = re.compile(r'_\d{4}_\d{2}_\d{2}$')


class Action:
    CREATE = 'CREATE'
    REPLACE = 'REPLACE'
    SKIP = 'SKIP'


def diag_key(text: str) -> str:
    """Ключ для сравнения названий диагнозов: регистр, пробелы, ё."""
    text = unicodedata.normalize('NFC', str(text)).lower().replace('ё', 'е')
    return re.sub(r'\s+', ' ', text).strip()


# ─── Ответы врачей ────────────────────────────────────────────────────────────

@dataclass
class AnswerBlock:
    """Один блок ФИО в одной таблице."""

    fio: str
    source: str            # «файл.xlsx / Лист1, строка 12»
    marks: set = field(default_factory=set)   # {(diag_key, tooth)}
    diag_names: dict = field(default_factory=dict)  # diag_key → как написано


@dataclass
class Answer:
    """Итоговый ответ по пациенту после объединения всех таблиц."""

    fio_key: str
    fio: str
    marks: set
    diag_names: dict
    sources: list
    conflict: str = ''
    note: str = ''


def _tooth(value) -> Optional[int]:
    try:
        number = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None
    return number if number in VALID_TEETH else None


def read_answer_blocks(path: Path) -> tuple[list[AnswerBlock], list[str]]:
    """Читает все листы одной таблицы ответов. Возвращает (блоки, ошибки)."""
    import openpyxl  # тяжёлый импорт — только когда реально читаем

    path = Path(path)
    blocks: list[AnswerBlock] = []
    errors: list[str] = []
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = ws.iter_rows(values_only=True)
            header = next(rows, None)
            if not header:
                continue
            teeth = {i: _tooth(v) for i, v in enumerate(header) if i >= 2}
            if not any(teeth.values()):
                continue  # лист не похож на таблицу ответов

            current: Optional[AnswerBlock] = None
            seen_diags: set = set()
            for row_no, row in enumerate(rows, start=2):
                row = tuple(row) + (None,) * max(0, len(header) - len(row))
                name, diag = row[0], row[1]
                where = f'{path.name} / {ws.title}, строка {row_no}'

                if name not in (None, '') and str(name).strip():
                    current = AnswerBlock(fio=str(name).strip(), source=where)
                    blocks.append(current)
                    seen_diags = set()
                if diag in (None, '') or not str(diag).strip():
                    continue

                dkey = diag_key(diag)
                # Повтор того же диагноза под одним ФИО — начался новый блок
                # без ФИО (заготовка в конце листа или забытое имя).
                orphan = current is None or dkey in seen_diags
                if orphan:
                    current = None
                seen_diags.add(dkey)

                marked = [teeth[i] for i, v in enumerate(row)
                          if i >= 2 and teeth.get(i)
                          and v not in (None, '') and str(v).strip().lower() in YES_VALUES]
                odd = [str(v) for i, v in enumerate(row)
                       if i >= 2 and v not in (None, '')
                       and str(v).strip().lower() not in YES_VALUES]
                if orphan:
                    if marked:
                        errors.append(f'{where}: отметки без ФИО (блок «{diag}»)')
                    continue
                if odd:
                    errors.append(f'{where}: непонятные значения {odd[:5]} у «{current.fio}» — пропущены')
                current.diag_names.setdefault(dkey, str(diag).strip())
                for tooth in marked:
                    current.marks.add((dkey, tooth))
    finally:
        wb.close()
    return blocks, errors


def load_answers(paths: Iterable[Path]) -> tuple[dict, list[str]]:
    """Читает все таблицы и объединяет блоки одного пациента.

    Один и тот же пациент встречается в нескольких таблицах. Если все
    непустые блоки совпадают — берётся этот ответ. Если отличаются — конфликт,
    задача не заполняется. Пустой блок рядом с заполненным не считается
    конфликтом: так выглядят незаполненные строки в одной из таблиц.
    """
    by_fio: dict[str, list[AnswerBlock]] = {}
    errors: list[str] = []
    for path in paths:
        blocks, errs = read_answer_blocks(path)
        errors.extend(errs)
        for block in blocks:
            by_fio.setdefault(normalize_text(block.fio), []).append(block)

    answers: dict[str, Answer] = {}
    for key, blocks in by_fio.items():
        names = {}
        for b in blocks:
            names.update(b.diag_names)
        filled = [b for b in blocks if b.marks]
        distinct = {frozenset(b.marks) for b in filled}
        answer = Answer(
            fio_key=key, fio=blocks[0].fio,
            marks=set(next(iter(distinct))) if len(distinct) == 1 else set(),
            diag_names=names, sources=[b.source for b in blocks])
        if len(distinct) > 1:
            answer.conflict = 'ответы в таблицах расходятся: ' + '; '.join(
                f'{b.source} ({len(b.marks)} отм.)' for b in filled)
        elif len(blocks) > 1 and len(filled) < len(blocks) and filled:
            answer.note = f'пустых блоков {len(blocks) - len(filled)} из {len(blocks)} не учтены'
        answers[key] = answer
    return answers, errors


# ─── Реестр снимков ───────────────────────────────────────────────────────────

@dataclass
class Registry:
    exact: dict    # normalize_text(Исходный) → {fio_key}
    loose: dict    # loose_key(Исходный) → {fio_key}
    scans: dict    # fio_key → {scan_key(Исходный): Исходный}


def scan_key(text: str) -> str:
    """Идентичность снимка: `noname_1900_01_01(1)` и `noname_1900_01_01_(1)` — один снимок."""
    return re.sub(r'[\W_]+', '', normalize_text(text))


# Основной лист реестра — тот же, что читает пайплайн (IMG_REGISTRY_SHEET_NAME).
MAIN_REGISTRY_SHEET = 'Все снимки по второму этапу'


def load_registry(path: Path, main_sheet: str = MAIN_REGISTRY_SHEET) -> Registry:
    """Собирает «Исходный → ФИО врача».

    Сначала читается основной лист, затем остальные листы с теми же столбцами,
    но с них берутся только снимки, которых на основном листе нет: на листе
    «1 пачка» есть строки со сдвигом ФИО, и смешивать их с основным нельзя.
    """
    import openpyxl

    reg = Registry(exact={}, loose={}, scans={})
    wb = openpyxl.load_workbook(Path(path), read_only=True, data_only=True)
    try:
        sheets = sorted(wb.worksheets, key=lambda ws: ws.title != main_sheet)
        for ws in sheets:
            rows = ws.iter_rows(values_only=True)
            header = [str(h).strip() if h is not None else '' for h in (next(rows, None) or ())]
            if REGISTRY_SOURCE_COL not in header or REGISTRY_FIO_COL not in header:
                continue
            src_i, fio_i = header.index(REGISTRY_SOURCE_COL), header.index(REGISTRY_FIO_COL)
            known = set(reg.exact)
            for row in rows:
                if len(row) <= max(src_i, fio_i):
                    continue
                src, fio = row[src_i], row[fio_i]
                if not src or not fio or str(fio).strip().lower() in ('нет', '#n/a'):
                    continue
                exact, fio_key = normalize_text(str(src)), normalize_text(str(fio))
                if exact in known:
                    continue
                reg.exact.setdefault(exact, set()).add(fio_key)
                reg.loose.setdefault(loose_key(str(src)), set()).add(fio_key)
                reg.scans.setdefault(fio_key, {}).setdefault(scan_key(str(src)), str(src).strip())
    finally:
        wb.close()
    return reg


# ─── План ─────────────────────────────────────────────────────────────────────

@dataclass
class PlanItem:
    stage_name: str = ''
    study_title: str = ''
    stage_study_id: Optional[int] = None
    fio: str = ''
    action: str = Action.SKIP
    reason: str = ''
    note: str = ''
    marks_count: int = 0
    existing_marks: int = 0
    result: str = ''
    sources: str = ''
    marks: list = field(default_factory=list, repr=False)  # [(diagnosis_id, tooth)]


def resolve_diagnoses(stage: Stage, diag_keys: Iterable[str],
                      overrides: Optional[dict] = None) -> dict:
    """Сопоставляет названия из таблиц с диагнозами этапа: {diag_key: Diagnosis}.

    `overrides` — {«название в таблице»: «текст диагноза на сайте»}.
    Бросает ValueError со списком того, что есть на этапе.
    """
    overrides = {diag_key(k): diag_key(v) for k, v in (overrides or {}).items()}
    by_text: dict[str, list[Diagnosis]] = {}
    for d in Diagnosis.objects.filter(stage=stage):
        by_text.setdefault(diag_key(d.diagnosis_text), []).append(d)

    result, missing = {}, []
    for key in sorted(set(diag_keys)):
        target = overrides.get(key, key)
        found = by_text.get(target, [])
        if len(found) == 1:
            result[key] = found[0]
        elif len(found) > 1:
            missing.append(f'«{target}» — несколько диагнозов с таким текстом')
        else:
            missing.append(f'«{target}»')
    if missing:
        have = ', '.join(f'«{d[0].diagnosis_text}»' for d in by_text.values()) or 'ничего'
        raise ValueError(
            f'На этапе {stage.pk} «{stage.name}» не найдены диагнозы: {", ".join(missing)}. '
            f'Есть: {have}. Сопоставьте вручную через --diagnosis "Коронка=<текст на сайте>".')
    return result


def _find_fio(title: str, reg: Registry, answers: dict) -> tuple[set, str]:
    """Возвращает (ключи ФИО врачей, пояснение, как нашли)."""
    exact = normalize_text(title)
    if exact in reg.exact:
        return reg.exact[exact], ''
    lkey = loose_key(title)
    if lkey in reg.loose:
        return reg.loose[lkey], f'по реестру через упрощённое имя «{lkey}»'
    name_only = _BIRTH_DATE_TAIL_RE.sub('', lkey)
    if name_only in answers:
        return {name_only}, f'напрямую по ФИО «{name_only}» (в реестре нет)'
    return set(), ''


def build_plan(stages: list[Stage], expert, answers: dict, reg: Registry,
               diagnoses_by_stage: dict, replace: bool = False,
               all_scans: bool = False) -> tuple[list[PlanItem], list[PlanItem]]:
    """Строит план, ничего не меняя.

    Возвращает (план по задачам, ответы врачей без задачи на этапах).
    """
    tasks = list(StageStudy.objects.filter(stage__in=stages)
                 .select_related('study', 'stage').order_by('stage__order', 'study__title'))
    existing = {}
    for m in ToothDiagnosisMark.objects.filter(stage_study__in=tasks, expert=expert):
        existing.setdefault(m.stage_study_id, {})[(m.diagnosis_id, m.tooth_number)] = m.is_present

    items, used_fio = [], set()
    for ss in tasks:
        item = PlanItem(stage_name=ss.stage.name, study_title=ss.study.title, stage_study_id=ss.pk)
        items.append(item)
        current = existing.get(ss.pk, {})
        item.existing_marks = sum(1 for v in current.values() if v)

        fios, how = _find_fio(ss.study.title, reg, answers)
        item.note = how
        if not fios:
            item.reason = 'снимка нет в реестре, ФИО не найдено'
            continue
        # В реестре у снимка бывает и транслит-заглушка, и русское ФИО:
        # в расчёт идут только те, по которым есть ответы.
        answered = {f for f in fios if f in answers}
        if len(answered) == 1 and len(fios) > 1:
            item.note = '; '.join(filter(None, [
                item.note, 'в реестре ещё: ' + ', '.join(sorted(fios - answered))]))
        fios = answered or fios
        if len(fios) > 1:
            item.reason = 'в реестре несколько ФИО: ' + ', '.join(sorted(fios))
            continue
        fio_key = next(iter(fios))
        item.fio = fio_key
        answer = answers.get(fio_key)
        if answer is None:
            item.reason = 'нет ответов врачей по этому ФИО'
            continue
        used_fio.add(fio_key)
        item.fio = answer.fio
        item.sources = ' | '.join(answer.sources)
        if answer.conflict:
            item.reason = answer.conflict
            continue
        scans = reg.scans.get(fio_key, {})
        if len(scans) > 1 and not all_scans:
            item.reason = ('у ФИО несколько снимков, неизвестно, какой смотрел врач '
                           '(см. --all-scans): ' + ', '.join(sorted(scans.values())))
            continue
        if answer.note:
            item.note = '; '.join(filter(None, [item.note, answer.note]))

        diag_map = diagnoses_by_stage[ss.stage_id]
        item.marks = sorted((diag_map[d].pk, tooth) for d, tooth in answer.marks)
        item.marks_count = len(item.marks)

        target = {k: True for k in item.marks}
        current_true = {k for k, v in current.items() if v}
        if not current_true:
            if not item.marks:
                item.reason = 'у врача нет ни одной отметки «да»'
                continue
            item.action = Action.CREATE
        elif current_true == set(target):
            item.reason = 'матрица эксперта уже совпадает с ответом врача'
        elif replace:
            item.action = Action.REPLACE
        else:
            item.reason = 'у эксперта уже есть отметки (см. --replace)'

    unmatched = [
        PlanItem(fio=a.fio, reason='нет задачи на выбранных этапах',
                 marks_count=len(a.marks), sources=' | '.join(a.sources))
        for key, a in sorted(answers.items()) if key not in used_fio]
    return items, unmatched


# ─── Применение ───────────────────────────────────────────────────────────────

def _apply_one(item: PlanItem, expert) -> None:
    History = ToothDiagnosisMarkHistory
    with transaction.atomic():
        ss = StageStudy.objects.select_for_update().get(pk=item.stage_study_id)
        current = {(m.diagnosis_id, m.tooth_number): m
                   for m in ToothDiagnosisMark.objects.filter(stage_study=ss, expert=expert)}
        if item.action == Action.CREATE and any(m.is_present for m in current.values()):
            raise RuntimeError('пока строился план, эксперт уже начал заполнять матрицу')
        target = set(item.marks)
        created = changed = 0
        for key in sorted(target | set(current)):
            want = key in target
            mark = current.get(key)
            if mark is None:
                if not want:
                    continue
                ToothDiagnosisMark.objects.create(
                    stage_study=ss, diagnosis_id=key[0], tooth_number=key[1],
                    expert=expert, is_present=True)
                action = History.Action.CREATE
                created += 1
            elif mark.is_present != want:
                mark.is_present = want
                mark.save(update_fields=['is_present'])
                action = History.Action.UPDATE
                changed += 1
            else:
                continue
            History.objects.create(
                stage_study=ss, diagnosis_id=key[0], tooth_number=key[1],
                expert=expert, is_present=want, action=action)
    item.result = f'ok: создано {created}, изменено {changed}'


def apply_plan(items: list[PlanItem], expert) -> list[PlanItem]:
    """Выполняет CREATE/REPLACE. Ошибка по одной задаче не останавливает остальные."""
    for item in items:
        if item.action == Action.SKIP:
            continue
        try:
            _apply_one(item, expert)
        except Exception as exc:  # noqa: BLE001 — фиксируем в отчёте и идём дальше
            item.result = f'ошибка: {exc}'
    return items


REPORT_FIELDS = [
    'stage_name', 'study_title', 'stage_study_id', 'fio', 'action', 'reason',
    'result', 'marks_count', 'existing_marks', 'note', 'sources',
]


def write_report(items: list[PlanItem], unmatched: list[PlanItem],
                 errors: list[str], path: Path) -> None:
    """CSV в UTF-8 с BOM и `;` — открывается в Excel. Внизу — ответы без задач и ошибки чтения."""
    with Path(path).open('w', newline='', encoding='utf-8-sig') as fh:
        writer = csv.DictWriter(fh, fieldnames=REPORT_FIELDS, delimiter=';', extrasaction='ignore')
        writer.writeheader()
        for item in items + unmatched:
            writer.writerow(asdict(item))
        for err in errors:
            writer.writerow({'action': 'ERROR', 'reason': err})
