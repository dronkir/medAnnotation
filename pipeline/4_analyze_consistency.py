"""Согласованность разметчиков: IoU между вариантами разметки одного снимка.

Для каждого снимка, который разметили двое и больше разметчиков, и для
каждого сегмента считаются:

- общий IoU: объём, который отметили все разметчики, делённый на объём,
  который отметил хотя бы один (пересечение всех масок / объединение);
- попарные IoU и Dice для каждой пары разметчиков.

Это переработанный `2_analyze_consistency.py`. Отличия от исходника:
- пациент сопоставляется по точному совпадению нормализованного имени
  папки, а не по `endswith` (раньше «petrov» склеивался с «a_petrov»);
- снимок, размеченный одним разметчиком, пропускается с причиной, а не
  получает IoU = 100% (маска с самой собой);
- маски разного размера, отсутствующие и нечитаемые файлы попадают в лист
  `skipped`, а не роняют весь расчёт;
- пара, где сегмент не отметил ни один из двоих, не считается
  (раньше ей ставился IoU = 0, что занижало статистику);
- маска читается один раз, а метки считаются за один проход по вокселям
  переднего плана, а не по полному объёму на каждый сегмент и каждую пару;
- попарные результаты лежат по строке на пару, а не строкой
  «('a', 'b'), ...» в одной ячейке, так что их можно фильтровать в Excel.

Результаты:
- XLSX `consistency_<datetime>.xlsx` в `REPORTS_DIRPATH` (или `--reports`);
- JSON для страницы `/dashboard/reports/consistency/` (`--json-out`),
  его нужно положить в `REPORTS_DATA_DIR` на сервере.

Запуск:
    python 4_analyze_consistency.py
    python 4_analyze_consistency.py --source <маски> --json-out ./consistency_report.json
    python 4_analyze_consistency.py --stage 1 --warn-iou 0.6
"""

import argparse
import importlib
import json
import os
import sys
from datetime import datetime
from itertools import combinations
from time import time

import numpy as np
import pandas as pd

from constants import (
    REPORTS_DIRPATH,
    SEG3D_FILENAME,
    SEG3D_PARENT_DIRPATH,
    validate_config,
)
from functions import create_labels_dict

# Сбор масок, чтение и попарный подсчёт уже есть в `3_analyze_annotations.py`:
# берём оттуда, чтобы обе проверки одинаково находили и читали файлы.
_analyze = importlib.import_module('3_analyze_annotations')
collect_masks = _analyze.collect_masks
load_seg3d = _analyze.load_seg3d
pairwise_scores = _analyze.pairwise_scores

# Общий IoU ниже порога подсвечивается как расхождение.
IOU_WARN_THRESHOLD = 0.5

# Сколько вокселей обрабатывать за раз (по первой оси), чтобы не держать
# в памяти полноразмерные промежуточные массивы.
CHUNK_VOXELS = 16_000_000

JSON_FILENAME = 'consistency_report.json'


def _round(value, digits: int = 4):
    """Округляет число; None оставляет как есть."""
    return None if value is None else round(float(value), digits)


def group_scores(arrays: list) -> dict:
    """Считает общий IoU нескольких масок одного снимка по каждой метке.

    Пересечение — воксели, где метку поставили все разметчики, объединение —
    где её поставил хотя бы один. Считаются только воксели, отмеченные хоть
    кем-то, кусками вдоль первой оси.

    Аргументы:
        arrays: Список 3D-масок одинаковой формы (не меньше двух).

    Возвращает:
        Словарь `метка -> {'intersection', 'union', 'iou', 'marked_by'}`,
        где `marked_by` — индексы масок, в которых метка встречается.
        Ключ 0 — агрегат по всему переднему плану (метки не различаются).
    """
    shape = arrays[0].shape
    step = max(1, CHUNK_VOXELS // max(1, int(np.prod(shape[1:]))))

    intersection = dict()
    union = dict()
    marked_by = dict()

    for start in range(0, shape[0], step):
        parts = [a[start:start + step] for a in arrays]
        selection = parts[0] != 0
        for part in parts[1:]:
            np.logical_or(selection, part != 0, out=selection)
        if not selection.any():
            continue

        # Только передний план: (число масок, число отмеченных вокселей).
        stacked = np.stack([part[selection] for part in parts])

        # Передний план без учёта меток.
        nonzero = stacked != 0
        intersection[0] = intersection.get(0, 0) + int(nonzero.all(axis=0).sum())
        union[0] = union.get(0, 0) + int(stacked.shape[1])

        for label in np.unique(stacked):
            label = int(label)
            if label == 0:
                continue
            has_label = stacked == label
            intersection[label] = intersection.get(label, 0) + int(has_label.all(axis=0).sum())
            union[label] = union.get(label, 0) + int(has_label.any(axis=0).sum())
            marked = marked_by.setdefault(label, set())
            marked.update(int(i) for i in np.flatnonzero(has_label.any(axis=1)))

    marked_by[0] = {i for i, a in enumerate(arrays) if np.any(a)}

    scores = dict()
    for label, union_voxels in union.items():
        inter_voxels = intersection.get(label, 0)
        scores[label] = {
            'intersection': inter_voxels,
            'union': union_voxels,
            'iou': inter_voxels / union_voxels if union_voxels else None,
            'marked_by': sorted(marked_by.get(label, set()))}
    return scores


def _annotation_names(patient_masks: list) -> list:
    """Подписи вариантов разметки: имя разметчика, при повторе — с папкой.

    Один разметчик может иметь две папки одного пациента (повторный снимок).
    Исходный скрипт затирал одну из них в словаре; здесь обе остаются.
    """
    counts = dict()
    for m in patient_masks:
        counts[m['marker_id']] = counts.get(m['marker_id'], 0) + 1
    return [
        m['marker_id'] if counts[m['marker_id']] == 1 else f"{m['marker_id']} ({m['patient_id']})"
        for m in patient_masks]


def analyze_consistency(masks: list, label_to_name: dict, n_labels: int) -> dict:
    """Считает согласованность по всем снимкам с несколькими разметками.

    Аргументы:
        masks: Список описаний масок из `collect_masks()`.
        label_to_name: Словарь `метка -> имя сегмента`.
        n_labels: Верхняя граница значений меток (для попарного подсчёта).

    Возвращает:
        Словарь со списками строк: `group`, `pairs`, `skipped`.
    """
    group_rows = list()
    pair_rows = list()
    skipped_rows = list()

    def seg_name(label: int) -> str:
        return 'ALL_FOREGROUND' if label == 0 else label_to_name.get(label, f'unknown_{label}')

    by_patient = dict()
    for m in masks:
        by_patient.setdefault(m['patient_key'], list()).append(m)

    total = len(by_patient)
    for counter, (patient_key, patient_masks) in enumerate(sorted(by_patient.items()), start=1):
        patient_masks = sorted(patient_masks, key=lambda x: (x['marker_id'], x['patient_id']))
        print(f'##### {counter}/{total}: {patient_key} ({len(patient_masks)} masks) #####')

        # Читаем маски; нечитаемые и отсутствующие откладываем с причиной.
        loaded = list()
        for m in patient_masks:
            if not m['file_exists']:
                skipped_rows.append({
                    'patient_key': patient_key, 'marker_id': m['marker_id'],
                    'reason': 'нет файла маски', 'detail': m['filepath']})
                continue
            try:
                loaded.append((m, load_seg3d(m['filepath'])))
            except Exception as error:  # noqa: BLE001 - одна битая маска не должна ронять весь расчёт
                skipped_rows.append({
                    'patient_key': patient_key, 'marker_id': m['marker_id'],
                    'reason': 'ошибка чтения', 'detail': str(error)})

        if len(loaded) < 2:
            if len(patient_masks) == 1 and loaded:
                skipped_rows.append({
                    'patient_key': patient_key, 'marker_id': loaded[0][0]['marker_id'],
                    'reason': 'один разметчик', 'detail': ''})
            elif len(patient_masks) > 1:
                skipped_rows.append({
                    'patient_key': patient_key, 'marker_id': '',
                    'reason': 'меньше двух читаемых масок', 'detail': ''})
            continue

        # Маски разного размера совместить нельзя: берём самую частую форму.
        shapes = [a.shape for _, a in loaded]
        main_shape = max(set(shapes), key=shapes.count)
        if len(set(shapes)) > 1:
            for m, a in loaded:
                if a.shape != main_shape:
                    skipped_rows.append({
                        'patient_key': patient_key, 'marker_id': m['marker_id'],
                        'reason': 'размер не совпадает',
                        'detail': f'{a.shape} вместо {main_shape}'})
            loaded = [(m, a) for m, a in loaded if a.shape == main_shape]
            if len(loaded) < 2:
                continue

        names = _annotation_names([m for m, _ in loaded])
        arrays = [a for _, a in loaded]

        for label, s in sorted(group_scores(arrays).items()):
            group_rows.append({
                'patient_key': patient_key,
                'seg_name': seg_name(label),
                'label': label,
                'n_markers': len(arrays),
                'markers': ', '.join(names),
                'marked_by': ', '.join(names[i] for i in s['marked_by']),
                'marked_by_list': [names[i] for i in s['marked_by']],
                'markers_list': names,
                'n_marked_by': len(s['marked_by']),
                'iou': _round(s['iou']),
                'intersection_voxels': s['intersection'],
                'union_voxels': s['union']})

        for i, j in combinations(range(len(arrays)), 2):
            for label, s in sorted(pairwise_scores(arrays[i], arrays[j], n_labels).items()):
                pair_rows.append({
                    'patient_key': patient_key,
                    'marker_a': names[i],
                    'marker_b': names[j],
                    'seg_name': seg_name(label),
                    'label': label,
                    'iou': _round(s['iou']),
                    'dice': _round(s['dice']),
                    'voxels_a': s['voxels_a'],
                    'voxels_b': s['voxels_b'],
                    'intersection_voxels': s['intersection'],
                    'both_present': int(s['voxels_a'] > 0 and s['voxels_b'] > 0)})

        del arrays, loaded

    return {'group': group_rows, 'pairs': pair_rows, 'skipped': skipped_rows}


def _mean(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 4) if values else None


def build_report(result: dict, warn_iou: float, source: str) -> dict:
    """Собирает данные для страницы отчёта на сервере.

    Аргументы:
        result: Результат `analyze_consistency()`.
        warn_iou: Порог общего IoU, ниже которого сегмент подсвечивается.
        source: Директория с масками (для подписи на странице).

    Возвращает:
        Словарь, пригодный для `json.dump`.
    """
    group = [r for r in result['group'] if r['label'] != 0]
    foreground = {r['patient_key']: r for r in result['group'] if r['label'] == 0}

    # Минимальный попарный IoU по сегменту, только среди пар, где сегмент есть у обоих.
    min_pair = dict()
    for p in result['pairs']:
        if not p['both_present'] or p['label'] == 0:
            continue
        key = (p['patient_key'], p['seg_name'])
        if key not in min_pair or p['iou'] < min_pair[key]['iou']:
            min_pair[key] = p

    patients = dict()
    for r in group:
        patient = patients.setdefault(r['patient_key'], {
            'patient': r['patient_key'],
            'markers': r['markers_list'],
            'iou_foreground': _round(foreground.get(r['patient_key'], {}).get('iou')),
            'segments': []})
        worst = min_pair.get((r['patient_key'], r['seg_name']))
        patient['segments'].append({
            'seg': r['seg_name'],
            'iou': r['iou'],
            'marked_by': r['marked_by_list'],
            'missed_by': [m for m in r['markers_list'] if m not in r['marked_by_list']],
            'worst_pair': [worst['marker_a'], worst['marker_b']] if worst else None,
            'worst_pair_iou': worst['iou'] if worst else None,
            'low': r['iou'] is not None and r['iou'] < warn_iou})
    for patient in patients.values():
        ious = [s['iou'] for s in patient['segments'] if s['iou'] is not None]
        patient['min_iou'] = min(ious) if ious else None
        patient['low_count'] = sum(s['low'] for s in patient['segments'])

    by_segment = dict()
    for r in group:
        by_segment.setdefault(r['seg_name'], []).append(r)
    segments = [{
        'seg': seg,
        'patients': len(rows),
        'mean_iou': _mean(r['iou'] for r in rows),
        'min_iou': min((r['iou'] for r in rows if r['iou'] is not None), default=None),
        'low_count': sum(1 for r in rows if r['iou'] is not None and r['iou'] < warn_iou),
        'one_sided': sum(1 for r in rows if r['n_marked_by'] < r['n_markers'])}
        for seg, rows in sorted(by_segment.items())]

    pair_stats = dict()
    for p in result['pairs']:
        if p['label'] != 0:
            continue
        pair_stats.setdefault((p['marker_a'], p['marker_b']), []).append(p['iou'])
    pairs = [{
        'a': a, 'b': b, 'patients': len(v), 'mean_iou_foreground': _mean(v)}
        for (a, b), v in sorted(pair_stats.items())]

    return {
        'version': 1,
        'created_at': datetime.now().isoformat(timespec='seconds'),
        'source': source,
        'warn_iou': warn_iou,
        'patients': sorted(
            patients.values(),
            key=lambda p: (p['min_iou'] is None, p['min_iou'] if p['min_iou'] is not None else 0)),
        'segments': segments,
        'pairs': pairs,
        'skipped': result['skipped']}


def write_json_atomic(data: dict, filepath: str) -> None:
    """Пишет JSON через временный файл: страница не увидит недописанный."""
    os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
    tmp = filepath + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, filepath)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        '--source', default=SEG3D_PARENT_DIRPATH,
        help='Директория с масками в структуре <разметчик>/<пациент>/<маска>.')
    parser.add_argument(
        '--reports', default=REPORTS_DIRPATH,
        help='Директория для XLSX-отчёта.')
    parser.add_argument(
        '--filename', default=SEG3D_FILENAME,
        help='Имя файла маски внутри директории пациента.')
    parser.add_argument(
        '--json-out', default=None,
        help=f'Куда записать JSON для сервера (по умолчанию <reports>/{JSON_FILENAME}).')
    parser.add_argument(
        '--warn-iou', type=float, default=IOU_WARN_THRESHOLD,
        help='Порог общего IoU (0..1), ниже которого сегмент считается расходящимся.')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)

    if (args.source == SEG3D_PARENT_DIRPATH) and (args.reports == REPORTS_DIRPATH):
        validate_config('4_analyze_consistency')

    started = time()
    current_datetime = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')

    labels = create_labels_dict()
    label_to_name = {int(v): k for k, v in labels.items() if k != 'background'}
    n_labels = max(label_to_name.keys()) + 1

    masks = collect_masks(args.source, args.filename)
    print(f'Masks found: {len(masks)}')
    if not masks:
        print('!!! Нечего анализировать: не найдено ни одной директории пациента !!!')
        return 1

    result = analyze_consistency(masks, label_to_name, n_labels)
    group_df = pd.DataFrame(result['group']).drop(
        columns=['marked_by_list', 'markers_list'], errors='ignore')
    pairs_df = pd.DataFrame(result['pairs'])
    skipped_df = pd.DataFrame(result['skipped'])

    report = build_report(result, args.warn_iou, args.source)

    os.makedirs(args.reports, exist_ok=True)
    xlsx_filepath = os.path.join(args.reports, f'consistency_{current_datetime}.xlsx')
    with pd.ExcelWriter(xlsx_filepath, engine='openpyxl') as writer:
        pd.DataFrame(report['segments'] or [{'info': 'нет данных'}]) \
            .to_excel(writer, sheet_name='summary_by_segment', index=False)
        (group_df if not group_df.empty else pd.DataFrame({'info': ['нет снимков с 2+ разметчиками']})) \
            .to_excel(writer, sheet_name='group_iou', index=False)
        if not pairs_df.empty:
            pairs_df.to_excel(writer, sheet_name='pairs', index=False)
        if report['pairs']:
            pd.DataFrame(report['pairs']).to_excel(writer, sheet_name='summary_by_pair', index=False)
        if not skipped_df.empty:
            skipped_df.to_excel(writer, sheet_name='skipped', index=False)
    print(f"XLSX report saved to: '{xlsx_filepath}'")

    json_filepath = args.json_out or os.path.join(args.reports, JSON_FILENAME)
    write_json_atomic(report, json_filepath)
    print(f"JSON for the server saved to: '{json_filepath}'")

    print(f'Consistency analyzed within {round((time() - started) / 60.0, 2)} minute(s).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
