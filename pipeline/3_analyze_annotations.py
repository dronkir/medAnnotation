"""Модуль для анализа качества разметки и согласованности разметчиков.

Скрипт работает с уже обработанными масками в формате NII.GZ
(результат работы `1_file_converter.py`) и решает две задачи:

1. QC отдельных масок: объёмы сегментов, число связных компонент,
   мелкие «шумовые» фрагменты, внутренние полости, касание границ объёма,
   пропущенные и лишние сегменты, пустые разметки.

2. Согласованность разметчиков: для пациентов, размеченных несколькими
   разметчиками, считаются попарные Dice и IoU по каждому сегменту,
   строится матрица среднего согласия и выявляются выбросы.

Результаты сохраняются в двух видах:
- XLSX-отчёт `annotation_analysis_<datetime>.xlsx` (несколько листов);
- самодостаточный HTML-дашборд `annotation_analysis_<datetime>.html`.

Запуск:
    python 3_analyze_annotations.py
    python 3_analyze_annotations.py --stage 1 --source <путь к маскам 1-го этапа>
    python 3_analyze_annotations.py --no-agreement --min-component-voxels 50
"""

import argparse
import html
import os
import sys
from datetime import datetime
from itertools import combinations
from time import time

import cc3d
import nibabel as nib
import numpy as np
import pandas as pd
from scipy.ndimage import binary_fill_holes

# Импорт из локальных скриптов.
# Импортируем явно, а не через `*`, чтобы не затирать имена
# из numpy/pandas и чтобы были видны реальные зависимости модуля.
from constants import (
    REPORTS_DIRPATH,
    SEG3D_FILENAME,
    SEG3D_PARENT_DIRPATH,
    validate_config,
)
from functions import create_labels_dict, normalize_text

############################
# Параметры анализа        #
############################

# Сегменты, которые ожидаются в разметке каждого этапа.
EXPECTED_SEG_NAMES = {
    1: [f'tooth_{i}{j}' for i in range(1, 5) for j in range(1, 9)],
    2: ['implant', 'koronka', 'shtift'],
    3: ['granulema', 'karies', 'parodontit', 'periodontit', 'resorbcii'],
}

# Связная компонента меньше этого размера считается «шумом»
# (случайный мазок кистью, не удалённый разметчиком).
MIN_COMPONENT_VOXELS = 20

# Сегмент меньше этого объёма считается подозрительно маленьким.
MIN_SEGMENT_VOLUME_MM3 = 5.0

# Доля объёма сегмента, которую должна занимать самая крупная компонента,
# чтобы сегмент считался «цельным».
MIN_LARGEST_COMPONENT_SHARE = 0.9

# Сегмент, у которого воксели лежат в этой приграничной полосе объёма,
# помечается как обрезанный границей снимка.
BORDER_MARGIN_VOXELS = 1

# Порог Dice, ниже которого пара разметок считается расходящейся.
DICE_WARN_THRESHOLD = 0.5

# Директории пациентов/разметчиков с такими префиксами не обрабатываются.
SKIP_DIRNAME_PREFIXES = ('_del_', '_', 'archive', '.')


############################
# Сбор путей к маскам      #
############################

def _is_skipped(dirname: str) -> bool:
    """Проверяет, нужно ли пропустить директорию.

    Аргументы:
        dirname: Имя директории (без пути).

    Возвращает:
        True, если директория помечена как исключённая из обработки.
    """
    return any(dirname.startswith(p) for p in SKIP_DIRNAME_PREFIXES)


def collect_masks(
        source_dirpath: str,
        seg3d_filename: str = SEG3D_FILENAME) -> list:
    """Собирает пути к маскам в структуре `<разметчик>/<пациент>/<маска>`.

    Аргументы:
        source_dirpath: Корневая директория с обработанными масками.
        seg3d_filename: Имя файла маски внутри директории пациента.

    Возвращает:
        Список словарей с ключами `marker_id`, `patient_id`, `patient_key`,
        `filepath`, `file_exists`.
    """
    masks = list()

    if not os.path.isdir(source_dirpath):
        raise NotADirectoryError(f"Не найдена директория с масками: '{source_dirpath}'")

    for marker_id in sorted(os.listdir(source_dirpath)):
        marker_dirpath = os.path.join(source_dirpath, marker_id)
        if (not os.path.isdir(marker_dirpath)) or _is_skipped(marker_id):
            continue

        for patient_id in sorted(os.listdir(marker_dirpath)):
            patient_dirpath = os.path.join(marker_dirpath, patient_id)
            if (not os.path.isdir(patient_dirpath)) or _is_skipped(patient_id):
                continue

            filepath = os.path.join(patient_dirpath, seg3d_filename)
            masks.append({
                'marker_id': marker_id,
                'patient_id': patient_id,
                # Нормализованный ИД нужен, чтобы сопоставить одного и того же
                # пациента у разных разметчиков (имена директорий отличаются).
                'patient_key': normalize_text(patient_id),
                'filepath': filepath,
                'file_exists': int(os.path.isfile(filepath))})

    return masks


############################
# QC одной маски           #
############################

def get_voxel_volume_mm3(affine3d: np.ndarray) -> float:
    """Рассчитывает объём одного вокселя по матрице аффинных преобразований.

    Аргументы:
        affine3d: Матрица аффинных преобразований NIfTI-файла.

    Возвращает:
        Объём вокселя в мм³.
    """
    return float(abs(np.linalg.det(affine3d[:3, :3])))


def count_hole_voxels(seg3d_binary: np.ndarray) -> int:
    """Считает воксели внутренних полостей в бинарной маске.

    Полости ищутся внутри ограничивающего параллелепипеда сегмента,
    чтобы не заполнять весь объём целиком.

    Аргументы:
        seg3d_binary: Бинарная 3D-маска одного сегмента.

    Возвращает:
        Количество вокселей, попавших внутрь сегмента, но не размеченных.
    """
    coords = np.argwhere(seg3d_binary)
    if coords.size == 0:
        return 0

    mins = coords.min(axis=0)
    maxs = coords.max(axis=0) + 1
    crop = seg3d_binary[mins[0]:maxs[0], mins[1]:maxs[1], mins[2]:maxs[2]]

    filled = binary_fill_holes(crop)
    return int(filled.sum() - crop.sum())


def touches_border(
        seg3d_binary: np.ndarray,
        margin: int = BORDER_MARGIN_VOXELS) -> int:
    """Проверяет, доходит ли сегмент до границы объёма.

    Аргументы:
        seg3d_binary: Бинарная 3D-маска одного сегмента.
        margin: Толщина приграничной полосы в вокселях.

    Возвращает:
        1, если сегмент касается границы объёма, иначе 0.
    """
    if margin < 1:
        return 0

    for axis in range(seg3d_binary.ndim):
        low = np.take(seg3d_binary, indices=range(margin), axis=axis)
        high = np.take(
            seg3d_binary,
            indices=range(seg3d_binary.shape[axis] - margin, seg3d_binary.shape[axis]),
            axis=axis)
        if low.any() or high.any():
            return 1

    return 0


def _label_counts(seg3d: np.ndarray) -> dict:
    """Число вокселей каждой метки. Считается по срезам, без копии всего объёма.

    `np.unique` сортирует копию массива, а `np.bincount` по всему объёму
    переводит его в int64 — на подробных снимках оба варианта съедают гигабайты.
    """
    if seg3d.size == 0:
        return dict()
    if not np.issubdtype(seg3d.dtype, np.integer) or seg3d.min() < 0:
        values, counts = np.unique(seg3d, return_counts=True)
        return {int(v): int(c) for v, c in zip(values, counts)}
    minlength = int(seg3d.max()) + 1
    total = np.zeros(minlength, dtype=np.int64)
    for k in range(seg3d.shape[0]):
        total += np.bincount(seg3d[k].ravel(), minlength=minlength)
    return {int(v): int(c) for v, c in enumerate(total) if c}


def _bbox_slices(seg3d_binary: np.ndarray) -> tuple:
    """Срезы ограничивающего параллелепипеда непустой бинарной маски (без argwhere)."""
    slices = list()
    for axis in range(seg3d_binary.ndim):
        other = tuple(a for a in range(seg3d_binary.ndim) if a != axis)
        nonzero = np.flatnonzero(seg3d_binary.any(axis=other))
        slices.append(slice(int(nonzero[0]), int(nonzero[-1]) + 1))
    return tuple(slices)


def _bbox_touches_border(bbox: tuple, shape: tuple, margin: int = BORDER_MARGIN_VOXELS) -> int:
    """То же, что `touches_border`, но по рамке сегмента, без прохода по объёму."""
    if margin < 1:
        return 0
    for sl, size in zip(bbox, shape):
        if sl.start < margin or sl.stop > size - margin:
            return 1
    return 0


def analyze_single_mask(
        seg3d: np.ndarray,
        voxel_volume_mm3: float,
        label_to_name: dict,
        expected_seg_names: list,
        min_component_voxels: int = MIN_COMPONENT_VOXELS) -> tuple:
    """Собирает QC-статистику по одной 3D-маске.

    Аргументы:
        seg3d: 3D-массив с метками сегментов.
        voxel_volume_mm3: Объём одного вокселя в мм³.
        label_to_name: Словарь `метка -> имя сегмента`.
        expected_seg_names: Имена сегментов, ожидаемые в разметке.
        min_component_voxels: Порог размера «шумовой» связной компоненты.

    Возвращает:
        Кортеж `(segment_rows, mask_summary)`, где `segment_rows` —
        список словарей по каждому найденному сегменту, а `mask_summary` —
        словарь со сводкой по маске в целом.
    """
    segment_rows = list()

    label_counts = _label_counts(seg3d)
    present_labels = [label for label in sorted(label_counts) if label != 0]
    present_names = list()
    unexpected_labels = list()

    for label in present_labels:
        seg_name = label_to_name.get(label, f'unknown_{label}')
        if seg_name in expected_seg_names:
            present_names.append(seg_name)
        else:
            unexpected_labels.append(f'{label}:{seg_name}')

        # Дальше всё считается внутри ограничивающего параллелепипеда сегмента:
        # на подробных снимках полный объём — сотни миллионов вокселей,
        # и связные компоненты (uint32) по всему объёму не помещались в память.
        seg3d_binary = (seg3d == label)
        bbox = _bbox_slices(seg3d_binary)
        border = _bbox_touches_border(bbox, seg3d_binary.shape)
        crop = np.ascontiguousarray(seg3d_binary[bbox])
        del seg3d_binary
        voxels = int(crop.sum())

        # Связные компоненты сегмента.
        cc = cc3d.connected_components(crop.view(np.uint8), connectivity=26)
        # bincount по меткам компонент: индекс 0 — фон.
        cc_sizes = np.bincount(cc.ravel())[1:]
        del cc
        components_count = int(cc_sizes.size)
        noise_components = int((cc_sizes < min_component_voxels).sum())
        noise_voxels = int(cc_sizes[cc_sizes < min_component_voxels].sum())
        largest_voxels = int(cc_sizes.max()) if cc_sizes.size else 0
        largest_share = (largest_voxels / voxels) if voxels else 0.0

        bbox_shape = tuple(int(sl.stop - sl.start) for sl in bbox)

        volume_mm3 = voxels * voxel_volume_mm3

        # Флаги проблем для этого сегмента.
        flags = list()
        if volume_mm3 < MIN_SEGMENT_VOLUME_MM3:
            flags.append('tiny_segment')
        if noise_components > 0:
            flags.append('noise_components')
        if largest_share < MIN_LARGEST_COMPONENT_SHARE:
            flags.append('fragmented')
        if border:
            flags.append('touches_border')
        holes = int(binary_fill_holes(crop).sum() - voxels)
        del crop
        if holes > 0:
            flags.append('has_holes')
        if seg_name not in expected_seg_names:
            flags.append('unexpected_segment')

        segment_rows.append({
            'seg_name': seg_name,
            'label': label,
            'voxels': voxels,
            'volume_mm3': round(volume_mm3, 3),
            'components': components_count,
            'noise_components': noise_components,
            'noise_voxels': noise_voxels,
            'largest_component_voxels': largest_voxels,
            'largest_component_share': round(largest_share, 4),
            'bbox_shape': str(bbox_shape),
            'hole_voxels': holes,
            'touches_border': border,
            'flags': ','.join(flags)})

    missing_seg_names = [i for i in expected_seg_names if i not in present_names]

    mask_flags = list()
    total_fg_voxels = int(sum(v for k, v in label_counts.items() if k != 0))
    if total_fg_voxels == 0:
        mask_flags.append('empty_mask')
    # Отсутствие части ожидаемых сегментов — норма (не у каждого пациента есть
    # имплант или коронка), поэтому список пропущенных сегментов сохраняется
    # как информация, а флаг ставится только когда нет вообще ничего целевого.
    elif not present_names:
        mask_flags.append('no_expected_segments')
    if unexpected_labels:
        mask_flags.append('unexpected_segments')
    if any('noise_components' in r['flags'] for r in segment_rows):
        mask_flags.append('noise_components')
    if any('fragmented' in r['flags'] for r in segment_rows):
        mask_flags.append('fragmented')

    mask_summary = {
        'shape': str(tuple(seg3d.shape)),
        'voxel_volume_mm3': round(voxel_volume_mm3, 6),
        'segments_count': len(present_labels),
        'expected_segments_count': len(set(present_names)),
        'total_fg_voxels': total_fg_voxels,
        'total_fg_volume_mm3': round(total_fg_voxels * voxel_volume_mm3, 3),
        'missing_seg_names': ','.join(missing_seg_names),
        'unexpected_labels': ','.join(unexpected_labels),
        'flags': ','.join(mask_flags)}

    return segment_rows, mask_summary


############################
# Согласованность          #
############################

def pairwise_scores(
        seg3d_a: np.ndarray,
        seg3d_b: np.ndarray,
        n_labels: int) -> dict:
    """Считает Dice и IoU для пары масок по всем меткам за один проход.

    Вместо попарного перебора бинарных масок строится матрица сопряжённости
    по вокселям, попавшим хотя бы в одну из разметок. Это на порядки быстрее
    и не требует памяти под промежуточные бинарные объёмы.

    Аргументы:
        seg3d_a: Первая 3D-маска с метками.
        seg3d_b: Вторая 3D-маска с метками (той же формы).
        n_labels: Верхняя граница значений меток (максимальная метка + 1).

    Возвращает:
        Словарь `метка -> {'dice', 'iou', 'voxels_a', 'voxels_b', 'intersection'}`,
        дополненный ключом 0 для агрегата по всему переднему плану.
    """
    # Матрица копится по кускам вдоль первой оси: так во временных массивах
    # лежит только кусок объёма, а не три полноразмерные маски.
    confusion = np.zeros((n_labels, n_labels), dtype=np.int64)
    step = max(1, 16_000_000 // max(1, int(np.prod(seg3d_a.shape[1:]))))
    for start in range(0, seg3d_a.shape[0], step):
        part_a = seg3d_a[start:start + step]
        part_b = seg3d_b[start:start + step]
        selection = part_a != 0
        np.logical_or(selection, part_b != 0, out=selection)
        a_values = part_a[selection].astype(np.int64)
        b_values = part_b[selection].astype(np.int64)
        confusion += np.bincount(
            a_values * n_labels + b_values,
            minlength=n_labels * n_labels).reshape(n_labels, n_labels)

    counts_a = confusion.sum(axis=1)
    counts_b = confusion.sum(axis=0)

    scores = dict()
    for label in range(1, n_labels):
        voxels_a = int(counts_a[label])
        voxels_b = int(counts_b[label])
        if voxels_a == 0 and voxels_b == 0:
            continue
        intersection = int(confusion[label, label])
        union = voxels_a + voxels_b - intersection
        scores[label] = {
            'dice': round(2.0 * intersection / (voxels_a + voxels_b), 5),
            'iou': round(intersection / union, 5) if union else 0.0,
            'voxels_a': voxels_a,
            'voxels_b': voxels_b,
            'intersection': intersection}

    # Агрегат: любая разметка против любой разметки (метки игнорируются).
    # Передний план — из той же матрицы: строка/столбец 0 — фон.
    fg_a = int(confusion[1:, :].sum())
    fg_b = int(confusion[:, 1:].sum())
    fg_intersection = int(confusion[1:, 1:].sum())
    fg_union = fg_a + fg_b - fg_intersection
    scores[0] = {
        'dice': round(2.0 * fg_intersection / (fg_a + fg_b), 5) if (fg_a + fg_b) else 0.0,
        'iou': round(fg_intersection / fg_union, 5) if fg_union else 0.0,
        'voxels_a': fg_a,
        'voxels_b': fg_b,
        'intersection': fg_intersection}

    return scores


def load_seg3d(filepath: str) -> np.ndarray:
    """Читает 3D-маску из NII.GZ в массив меток.

    Метки проекта укладываются в 0..255, поэтому маска хранится в uint8:
    вдвое меньше памяти, чем int16, — важно для подробных снимков и для
    сравнения разметчиков, где в памяти одновременно 2-4 маски.
    """
    data = np.asanyarray(nib.load(filepath).dataobj)
    if data.size and data.min() >= 0 and data.max() <= 255:
        return data.astype(np.uint8)
    return data.astype(np.int16, copy=False)


def calc_agreement(
        masks: list,
        label_to_name: dict,
        n_labels: int,
        readable_keys: set) -> tuple:
    """Считает попарное согласие разметчиков по всем общим пациентам.

    Маски загружаются группами по пациенту и освобождаются сразу после
    сравнения: держать в памяти весь набор 3D-массивов нельзя — на реальных
    данных это десятки гигабайт.

    Аргументы:
        masks: Список описаний масок из `collect_masks()`.
        label_to_name: Словарь `метка -> имя сегмента`.
        n_labels: Верхняя граница значений меток.
        readable_keys: Множество `(marker_id, patient_id)`, которые успешно
            прочитались на этапе QC.

    Возвращает:
        Кортеж `(agreement_rows, shape_mismatch_rows)`.
    """
    agreement_rows = list()
    shape_mismatch_rows = list()

    # Сгруппировать маски по нормализованному ИД пациента.
    by_patient = dict()
    for m in masks:
        if not m['file_exists']:
            continue
        if (m['marker_id'], m['patient_id']) not in readable_keys:
            continue
        by_patient.setdefault(m['patient_key'], list()).append(m)

    for patient_key, patient_masks in sorted(by_patient.items()):
        if len(patient_masks) < 2:
            continue

        # Маски одного пациента (обычно 2-4 штуки) держим в памяти
        # только на время обработки этого пациента.
        arrays = {
            m['marker_id']: load_seg3d(m['filepath'])
            for m in patient_masks}

        for mask_a, mask_b in combinations(sorted(patient_masks, key=lambda x: x['marker_id']), 2):
            seg3d_a = arrays[mask_a['marker_id']]
            seg3d_b = arrays[mask_b['marker_id']]

            if seg3d_a.shape != seg3d_b.shape:
                shape_mismatch_rows.append({
                    'patient_key': patient_key,
                    'marker_a': mask_a['marker_id'],
                    'marker_b': mask_b['marker_id'],
                    'shape_a': str(seg3d_a.shape),
                    'shape_b': str(seg3d_b.shape),
                    'filepath_a': mask_a['filepath'],
                    'filepath_b': mask_b['filepath']})
                continue

            scores = pairwise_scores(seg3d_a, seg3d_b, n_labels)
            for label, s in sorted(scores.items()):
                # Сегмент есть только у одного разметчика — это не «низкое
                # согласие», а пропуск сегмента; считаем такие случаи отдельно.
                both_present = int(s['voxels_a'] > 0 and s['voxels_b'] > 0)
                agreement_rows.append({
                    'patient_key': patient_key,
                    'marker_a': mask_a['marker_id'],
                    'marker_b': mask_b['marker_id'],
                    'seg_name': 'ALL_FOREGROUND' if label == 0 else label_to_name.get(label, f'unknown_{label}'),
                    'label': label,
                    'dice': s['dice'],
                    'iou': s['iou'],
                    'voxels_a': s['voxels_a'],
                    'voxels_b': s['voxels_b'],
                    'intersection': s['intersection'],
                    'both_present': both_present,
                    'is_low_agreement': int(both_present and s['dice'] < DICE_WARN_THRESHOLD),
                    'is_one_sided': int(not both_present)})

        del arrays

    return agreement_rows, shape_mismatch_rows


############################
# HTML-дашборд             #
############################

_HTML_STYLE = """
:root {
  color-scheme: light dark;
  --bg: #f7f7f5; --card: #ffffff; --text: #1a1a18; --muted: #6b6b66;
  --line: #e3e3de; --accent: #2f6f4f; --warn: #b45309; --bad: #b42318;
}
@media (prefers-color-scheme: dark) {
  :root { --bg: #16171a; --card: #1e2024; --text: #e9e9e6; --muted: #9a9a94;
          --line: #2e3136; --accent: #6ab68b; --warn: #e0a33c; --bad: #f07167; }
}
* { box-sizing: border-box; }
body { margin: 0; padding: 32px 20px 64px; background: var(--bg); color: var(--text);
       font: 14px/1.5 -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; }
.wrap { max-width: 1180px; margin: 0 auto; }
h1 { font-size: 24px; margin: 0 0 4px; letter-spacing: -0.01em; }
h2 { font-size: 16px; margin: 40px 0 12px; letter-spacing: -0.005em; }
.sub { color: var(--muted); margin: 0 0 28px; font-size: 13px; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 14px 16px; }
.card .v { font-size: 24px; font-weight: 600; letter-spacing: -0.02em; }
.card .k { color: var(--muted); font-size: 12px; margin-top: 2px; }
.card.warn .v { color: var(--warn); }
.card.bad .v { color: var(--bad); }
.tablewrap { overflow-x: auto; background: var(--card); border: 1px solid var(--line); border-radius: 10px; }
table { border-collapse: collapse; width: 100%; font-size: 13px; }
th, td { padding: 8px 12px; text-align: left; border-bottom: 1px solid var(--line); white-space: nowrap; }
th { font-weight: 600; color: var(--muted); font-size: 12px; text-transform: uppercase;
     letter-spacing: 0.04em; position: sticky; top: 0; background: var(--card); }
tr:last-child td { border-bottom: none; }
td.num { text-align: right; font-variant-numeric: tabular-nums; }
.bar { display: inline-block; height: 8px; border-radius: 4px; background: var(--accent); vertical-align: middle; }
.tag { display: inline-block; padding: 1px 7px; border-radius: 20px; font-size: 11px;
       border: 1px solid var(--line); color: var(--muted); margin-right: 4px; }
.tag.bad { color: var(--bad); border-color: var(--bad); }
.tag.warn { color: var(--warn); border-color: var(--warn); }
.empty { padding: 20px; color: var(--muted); }
.note { color: var(--muted); font-size: 12px; margin: 8px 0 0; }
"""


def _esc(value) -> str:
    """Экранирует значение для безопасной вставки в HTML."""
    return html.escape('' if value is None else str(value))


def _flag_tags(flags: str) -> str:
    """Превращает строку флагов в набор HTML-меток."""
    if not flags:
        return '<span class="tag">ok</span>'
    bad = {'empty_mask', 'missing_segments', 'unexpected_segments', 'shape_mismatch'}
    out = list()
    for f in str(flags).split(','):
        f = f.strip()
        if not f:
            continue
        css = 'tag bad' if f in bad else 'tag warn'
        out.append(f'<span class="{css}">{_esc(f)}</span>')
    return ''.join(out) or '<span class="tag">ok</span>'


def _df_to_html(
        df: pd.DataFrame,
        max_rows: int = 200,
        flag_columns=('flags',),
        columns=None) -> str:
    """Рендерит DataFrame в HTML-таблицу с усечением и подсветкой флагов.

    Аргументы:
        df: Исходная таблица.
        max_rows: Максимальное число выводимых строк.
        flag_columns: Столбцы, значения которых рендерятся как метки-флаги.
        columns: Подмножество столбцов для вывода. Отсутствующие игнорируются.

    Возвращает:
        HTML-разметку таблицы.
    """
    if df is None or df.empty:
        return '<div class="tablewrap"><div class="empty">Нет данных</div></div>'

    if columns:
        df = df[[c for c in columns if c in df.columns]]

    shown = df.head(max_rows)
    head = ''.join(f'<th>{_esc(c)}</th>' for c in shown.columns)

    body_rows = list()
    for _, row in shown.iterrows():
        cells = list()
        for col in shown.columns:
            value = row[col]
            if not isinstance(value, (list, tuple, np.ndarray)) and pd.isna(value):
                cells.append('<td class="num">—</td>')
            elif col in flag_columns:
                cells.append(f'<td>{_flag_tags(value)}</td>')
            elif isinstance(value, (int, float, np.integer, np.floating)) and not isinstance(value, bool):
                cells.append(f'<td class="num">{_esc(value)}</td>')
            else:
                cells.append(f'<td>{_esc(value)}</td>')
        body_rows.append('<tr>' + ''.join(cells) + '</tr>')

    tail = ''
    if len(df) > max_rows:
        tail = f'<p class="note">Показаны первые {max_rows} из {len(df)} строк — полный список в XLSX-отчёте.</p>'

    return (f'<div class="tablewrap"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(body_rows)}</tbody></table></div>{tail}')


def _bar_table(df: pd.DataFrame, label_col: str, value_col: str, max_value: float = 1.0) -> str:
    """Рендерит таблицу со столбчатой шкалой для числового столбца."""
    if df is None or df.empty:
        return '<div class="tablewrap"><div class="empty">Нет данных</div></div>'

    rows = list()
    for _, row in df.iterrows():
        value = float(row[value_col]) if pd.notna(row[value_col]) else 0.0
        width = max(1, round(200 * min(value / max_value, 1.0))) if max_value else 1
        rows.append(
            f'<tr><td>{_esc(row[label_col])}</td>'
            f'<td class="num">{value:.3f}</td>'
            f'<td><span class="bar" style="width:{width}px"></span></td></tr>')

    return ('<div class="tablewrap"><table><thead><tr>'
            f'<th>{_esc(label_col)}</th><th>{_esc(value_col)}</th><th></th>'
            f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def build_html_dashboard(
        context: dict,
        output_filepath: str) -> None:
    """Собирает самодостаточный HTML-дашборд по результатам анализа.

    Аргументы:
        context: Словарь с DataFrame'ами и метаданными анализа.
        output_filepath: Путь к создаваемому HTML-файлу.

    Возвращает:
        None. Файл сохраняется на диск.
    """
    files_df = context['files_df']
    segments_df = context['segments_df']
    agreement_df = context['agreement_df']
    marker_summary_df = context['marker_summary_df']
    agreement_matrix_df = context['agreement_matrix_df']
    shape_mismatch_df = context['shape_mismatch_df']

    problem_files_df = files_df.loc[files_df['flags'] != ''] if not files_df.empty else files_df
    problem_segments_df = segments_df.loc[segments_df['flags'] != ''] if not segments_df.empty else segments_df

    low_agreement_df = pd.DataFrame()
    one_sided_df = pd.DataFrame()
    mean_dice_by_marker = pd.DataFrame()
    if not agreement_df.empty:
        low_agreement_df = agreement_df \
            .loc[(agreement_df['is_low_agreement'] == 1) & (agreement_df['label'] != 0)] \
            .sort_values('dice', ignore_index=True)
        one_sided_df = agreement_df \
            .loc[(agreement_df['is_one_sided'] == 1) & (agreement_df['label'] != 0)] \
            .reset_index(drop=True)

        fg = agreement_df.loc[agreement_df['label'] == 0]
        if not fg.empty:
            long_df = pd.concat([
                fg[['marker_a', 'dice']].rename({'marker_a': 'marker_id'}, axis=1),
                fg[['marker_b', 'dice']].rename({'marker_b': 'marker_id'}, axis=1)],
                ignore_index=True)
            mean_dice_by_marker = long_df \
                .groupby('marker_id', as_index=False)['dice'] \
                .mean() \
                .sort_values('dice', ascending=False, ignore_index=True)

    cards = [
        ('Масок', len(files_df), ''),
        ('Разметчиков', files_df['marker_id'].nunique() if not files_df.empty else 0, ''),
        ('Пациентов', files_df['patient_key'].nunique() if not files_df.empty else 0, ''),
        ('Сегментов', len(segments_df), ''),
        ('Масок с замечаниями', len(problem_files_df), 'warn' if len(problem_files_df) else ''),
        ('Пустых масок', int((files_df['flags'].str.contains('empty_mask', na=False)).sum()) if not files_df.empty else 0, 'bad'),
        ('Расхождений Dice', len(low_agreement_df), 'warn' if len(low_agreement_df) else ''),
        ('Пропусков сегмента', len(one_sided_df), 'warn' if len(one_sided_df) else ''),
    ]
    cards_html = ''.join(
        f'<div class="card {css}"><div class="v">{_esc(v)}</div><div class="k">{_esc(k)}</div></div>'
        for k, v, css in cards)

    parts = [
        f'<h1>Анализ разметки — этап {_esc(context["stage"])}</h1>',
        f'<p class="sub">{_esc(context["source_dirpath"])} · сформировано {_esc(context["created_at"])} · '
        f'обработано за {context["elapsed_min"]:.1f} мин</p>',
        f'<div class="cards">{cards_html}</div>',

        '<h2>Сводка по разметчикам</h2>',
        _df_to_html(marker_summary_df, max_rows=100, flag_columns=()),
    ]

    if not mean_dice_by_marker.empty:
        parts += [
            '<h2>Средний Dice разметчика со всеми остальными</h2>',
            _bar_table(mean_dice_by_marker, 'marker_id', 'dice'),
            '<p class="note">Dice считается по объединённой маске переднего плана '
            '(все сегменты вместе) для пациентов, размеченных более чем одним человеком.</p>',
        ]

    if not agreement_matrix_df.empty:
        parts += [
            '<h2>Матрица попарного согласия (средний Dice)</h2>',
            _df_to_html(agreement_matrix_df.reset_index(), max_rows=50, flag_columns=()),
        ]

    parts += [
        '<h2>Маски с замечаниями</h2>',
        _df_to_html(
            problem_files_df, max_rows=200,
            columns=['marker_id', 'patient_id', 'shape', 'segments_count',
                     'total_fg_volume_mm3', 'missing_seg_names', 'unexpected_labels', 'flags']),
        '<h2>Сегменты с замечаниями</h2>',
        _df_to_html(
            problem_segments_df, max_rows=300,
            columns=['marker_id', 'patient_id', 'seg_name', 'volume_mm3', 'components',
                     'noise_components', 'largest_component_share', 'hole_voxels',
                     'touches_border', 'flags']),
    ]

    if not low_agreement_df.empty:
        parts += [
            f'<h2>Расхождения разметчиков (Dice &lt; {DICE_WARN_THRESHOLD})</h2>',
            _df_to_html(
                low_agreement_df, max_rows=200, flag_columns=(),
                columns=['patient_key', 'marker_a', 'marker_b', 'seg_name',
                         'dice', 'iou', 'voxels_a', 'voxels_b']),
            '<p class="note">Оба разметчика разметили сегмент, но границы сильно разошлись — '
            'кандидаты на ручной пересмотр в 3D Slicer.</p>',
        ]

    if not one_sided_df.empty:
        parts += [
            '<h2>Сегмент разметил только один из пары</h2>',
            _df_to_html(
                one_sided_df, max_rows=200, flag_columns=(),
                columns=['patient_key', 'marker_a', 'marker_b', 'seg_name',
                         'voxels_a', 'voxels_b']),
            '<p class="note">Здесь Dice равен нулю не из-за расхождения границ, '
            'а потому что второй разметчик этот сегмент пропустил (или его действительно нет).</p>',
        ]

    if not shape_mismatch_df.empty:
        parts += [
            '<h2>Несовпадение размеров массивов</h2>',
            _df_to_html(shape_mismatch_df, max_rows=100, flag_columns=()),
            '<p class="note">Такие пары не сравнивались: маски сделаны для снимков разного разрешения.</p>',
        ]

    document = (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>Анализ разметки — этап {_esc(context["stage"])}</title>'
        f'<style>{_HTML_STYLE}</style></head><body><div class="wrap">'
        + ''.join(parts) +
        '</div></body></html>')

    with open(output_filepath, 'w', encoding='utf-8') as f:
        f.write(document)

    print(f"HTML dashboard saved to: '{output_filepath}'")


############################
# Точка входа              #
############################

def parse_args(argv=None) -> argparse.Namespace:
    """Разбирает аргументы командной строки."""
    parser = argparse.ArgumentParser(
        description='Анализ качества разметки и согласованности разметчиков.')
    parser.add_argument(
        '--source', default=SEG3D_PARENT_DIRPATH,
        help='Директория с масками в структуре <разметчик>/<пациент>/<маска>.')
    parser.add_argument(
        '--reports', default=REPORTS_DIRPATH,
        help='Директория для сохранения отчётов.')
    parser.add_argument(
        '--filename', default=SEG3D_FILENAME,
        help='Имя файла маски внутри директории пациента.')
    parser.add_argument(
        '--stage', type=int, default=2, choices=[1, 2, 3],
        help='Этап разметки: определяет список ожидаемых сегментов.')
    parser.add_argument(
        '--min-component-voxels', type=int, default=MIN_COMPONENT_VOXELS,
        help='Порог размера связной компоненты, ниже которого она считается шумом.')
    parser.add_argument(
        '--no-agreement', action='store_true',
        help='Не считать согласованность разметчиков (только QC масок).')
    parser.add_argument(
        '--no-html', action='store_true',
        help='Не создавать HTML-дашборд.')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    """Запускает полный анализ разметки и сохраняет отчёты."""
    args = parse_args(argv)

    # Если пути не переопределены аргументами, проверить конфигурацию.
    if (args.source == SEG3D_PARENT_DIRPATH) and (args.reports == REPORTS_DIRPATH):
        validate_config('3_analyze_annotations')

    global_start_time = time()
    current_datetime = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')

    labels = create_labels_dict()
    label_to_name = {int(v): k for k, v in labels.items() if k != 'background'}
    n_labels = max(label_to_name.keys()) + 1
    expected_seg_names = EXPECTED_SEG_NAMES[args.stage]

    os.makedirs(args.reports, exist_ok=True)

    masks = collect_masks(args.source, args.filename)
    print(f'Masks found: {len(masks)}')
    if not masks:
        print('!!! Нечего анализировать: не найдено ни одной директории пациента !!!')
        return 1

    file_rows = list()
    segment_rows = list()
    readable_keys = set()  # маски, которые удалось прочитать

    for counter, mask in enumerate(masks, start=1):
        print(f"##### {counter}/{len(masks)} {mask['marker_id']} / {mask['patient_id']} #####")

        base_row = {
            'marker_id': mask['marker_id'],
            'patient_id': mask['patient_id'],
            'patient_key': mask['patient_key'],
            'file_exists': mask['file_exists'],
            'filepath': mask['filepath']}

        if not mask['file_exists']:
            print('!!! No seg3d file !!!')
            file_rows.append({**base_row, 'flags': 'missing_file'})
            continue

        try:
            seg3d_nifti = nib.load(mask['filepath'])
            seg3d = load_seg3d(mask['filepath'])
            voxel_volume_mm3 = get_voxel_volume_mm3(seg3d_nifti.affine)
        except Exception as error:  # noqa: BLE001 - хотим продолжить обработку остальных масок
            print(f'!!! Read error: {error} !!!')
            file_rows.append({**base_row, 'flags': 'read_error', 'error': str(error)})
            continue

        mask_segments, mask_summary = analyze_single_mask(
            seg3d=seg3d,
            voxel_volume_mm3=voxel_volume_mm3,
            label_to_name=label_to_name,
            expected_seg_names=expected_seg_names,
            min_component_voxels=args.min_component_voxels)

        for row in mask_segments:
            segment_rows.append({
                'marker_id': mask['marker_id'],
                'patient_id': mask['patient_id'],
                **row})

        file_rows.append({**base_row, **mask_summary})
        readable_keys.add((mask['marker_id'], mask['patient_id']))

        # Массив больше не нужен: держать все маски в памяти нельзя.
        del seg3d

    files_df = pd.DataFrame(file_rows)
    if 'flags' not in files_df.columns:
        files_df['flags'] = ''
    files_df['flags'] = files_df['flags'].fillna('')
    segments_df = pd.DataFrame(segment_rows)

    # Согласованность разметчиков.
    agreement_df = pd.DataFrame()
    shape_mismatch_df = pd.DataFrame()
    agreement_matrix_df = pd.DataFrame()
    if not args.no_agreement:
        print('\n##### Agreement between markers #####')
        agreement_rows, shape_mismatch_rows = calc_agreement(
            masks=masks,
            label_to_name=label_to_name,
            n_labels=n_labels,
            readable_keys=readable_keys)
        agreement_df = pd.DataFrame(agreement_rows)
        shape_mismatch_df = pd.DataFrame(shape_mismatch_rows)
        print(f'Pairs compared: {len(agreement_df)}')

        if not agreement_df.empty:
            fg = agreement_df.loc[agreement_df['label'] == 0]
            if not fg.empty:
                # Симметричная матрица среднего Dice между разметчиками.
                symmetric = pd.concat([
                    fg[['marker_a', 'marker_b', 'dice']],
                    fg[['marker_b', 'marker_a', 'dice']].rename(
                        {'marker_b': 'marker_a', 'marker_a': 'marker_b'}, axis=1)],
                    ignore_index=True)
                agreement_matrix_df = symmetric \
                    .pivot_table(index='marker_a', columns='marker_b', values='dice', aggfunc='mean') \
                    .round(4)
                agreement_matrix_df.columns.name = None

    # Сводка по разметчикам.
    marker_summary_df = pd.DataFrame()
    if not files_df.empty:
        grouped = files_df.groupby('marker_id')
        marker_summary_df = pd.DataFrame({
            'masks': grouped.size(),
            'patients': grouped['patient_key'].nunique(),
            'missing_files': grouped['file_exists'].apply(lambda s: int((s == 0).sum())),
            'empty_masks': grouped['flags'].apply(lambda s: int(s.str.contains('empty_mask').sum())),
            'with_flags': grouped['flags'].apply(lambda s: int((s != '').sum())),
        }).reset_index()

        if not segments_df.empty:
            seg_grouped = segments_df.groupby('marker_id')
            seg_stats = pd.DataFrame({
                'segments': seg_grouped.size(),
                'noise_components': seg_grouped['noise_components'].sum(),
                'mean_volume_mm3': seg_grouped['volume_mm3'].mean().round(2),
            }).reset_index()
            marker_summary_df = marker_summary_df.merge(seg_stats, on='marker_id', how='left')

    # ---- XLSX-отчёт ----
    xlsx_filepath = os.path.join(
        args.reports, f'annotation_analysis_{current_datetime}.xlsx')
    with pd.ExcelWriter(xlsx_filepath, engine='openpyxl') as writer:
        (marker_summary_df if not marker_summary_df.empty else pd.DataFrame({'info': ['нет данных']})) \
            .to_excel(writer, sheet_name='summary_by_marker', index=False)
        files_df.to_excel(writer, sheet_name='masks', index=False)
        (segments_df if not segments_df.empty else pd.DataFrame({'info': ['нет сегментов']})) \
            .to_excel(writer, sheet_name='segments', index=False)
        if not files_df.empty:
            files_df.loc[files_df['flags'] != ''] \
                .to_excel(writer, sheet_name='masks_with_flags', index=False)
        if not segments_df.empty:
            segments_df.loc[segments_df['flags'] != ''] \
                .to_excel(writer, sheet_name='segments_with_flags', index=False)
        if not agreement_df.empty:
            agreement_df.to_excel(writer, sheet_name='agreement', index=False)
        if not agreement_matrix_df.empty:
            agreement_matrix_df.to_excel(writer, sheet_name='agreement_matrix')
        if not shape_mismatch_df.empty:
            shape_mismatch_df.to_excel(writer, sheet_name='shape_mismatch', index=False)
    print(f"\nXLSX report saved to: '{xlsx_filepath}'")

    elapsed_min = (time() - global_start_time) / 60.0

    # ---- HTML-дашборд ----
    if not args.no_html:
        html_filepath = xlsx_filepath.replace('.xlsx', '.html')
        build_html_dashboard(
            context={
                'stage': args.stage,
                'source_dirpath': args.source,
                'created_at': datetime.now().strftime('%d.%m.%Y %H:%M'),
                'elapsed_min': elapsed_min,
                'files_df': files_df,
                'segments_df': segments_df,
                'agreement_df': agreement_df,
                'agreement_matrix_df': agreement_matrix_df,
                'marker_summary_df': marker_summary_df,
                'shape_mismatch_df': shape_mismatch_df},
            output_filepath=html_filepath)

    print(f'Annotations analyzed within {round(elapsed_min, 2)} minute(s).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
