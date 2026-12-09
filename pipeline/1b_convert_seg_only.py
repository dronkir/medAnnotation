"""Облегчённая конвертация разметок SEG.NRRD в NII.GZ без снимков.

Зачем: `1_file_converter.py` конвертирует и снимки (DICOM), и разметки,
а матрицу аффинных преобразований для маски берёт из сконвертированного
снимка. Для анализа качества разметки (`3_analyze_annotations.py`) снимок
не нужен: объёмы, связные компоненты, Dice/IoU считаются по самой маске,
а геометрия (размер вокселя) есть в заголовке `.seg.nrrd`.

Скрипт:
1. обходит `<source>/<разметчик>/<пациент>/*.seg.nrrd`;
2. переводит метки сегментов в метки проекта (`create_labels_dict`)
   по имени сегмента, а при пустом имени — по цвету, как `1_file_converter.py`;
3. сохраняет `<output>/<разметчик>/<пациент>/seg3d_filled.nii.gz`
   с той же ориентацией срезов, что и основной конвертер;
4. пишет CSV-отчёт `seg_only_conversion_<datetime>.csv` в `<output>`.

Ограничение: матрица берётся из `.seg.nrrd`, а не из снимка, поэтому
маски годятся для QC и сравнения разметчиков, но не для наложения на снимки,
сконвертированные основным конвертером (знаки осей могут отличаться).

Запуск:
    python 1b_convert_seg_only.py --source /root/var/pipeline_data/nrrd_stage2 \
        --output /root/var/pipeline_data/seg3d_stage2 --stage 2
"""

import argparse
import csv
import os
import sys
from datetime import datetime
from time import time

import nibabel as nib
import numpy as np
import slicerio

from constants import (
    CORRECT_XY_SLICES_IN_IMG3D,
    SEG3D_FILENAME,
    SEG_COLOR_TO_ORIGINAL_SEG_NAME,
    SEG_COLOR_TO_SEG_NAME,
)
from functions import create_labels_dict

SKIP_DIRNAME_PREFIXES = ('_del_', '_', 'archive', '.')

# Переход из LPS (система координат Slicer) в RAS (NIfTI).
LPS_TO_RAS = np.diag([-1.0, -1.0, 1.0, 1.0])


def stage_labels(stage: int) -> dict:
    """Возвращает словарь `имя сегмента -> метка` для этапа (без фона)."""
    labels = create_labels_dict(
        teeth=(stage == 1),
        implants=(stage == 2),
        diseases=(stage == 3))
    labels.pop('background', None)
    return labels


def find_seg_files(patient_dirpath: str) -> list:
    """Ищет файлы `*.seg.nrrd` в папке пациента (включая вложенные)."""
    found = list()
    for dirpath, dirnames, filenames in os.walk(patient_dirpath):
        dirnames[:] = [d for d in dirnames if not d.startswith(SKIP_DIRNAME_PREFIXES)]
        for name in filenames:
            if name.startswith(('.', '~')):
                continue
            if name.lower().endswith('.seg.nrrd'):
                found.append(os.path.join(dirpath, name))
    return sorted(found)


def resolve_seg_name(segment: dict) -> tuple:
    """Определяет имя сегмента: по имени, а при пустом имени — по цвету.

    Возвращает:
        Кортеж `(имя для маски, исходное имя)`.
    """
    name = (segment.get('name') or '').strip()
    if name:
        return name, name
    color = segment.get('color')
    if color is None:
        return 'noname', 'noname'
    color_255 = tuple(int(round(c * 255, 0)) for c in color)
    return (SEG_COLOR_TO_SEG_NAME.get(color_255, 'noname'),
            SEG_COLOR_TO_ORIGINAL_SEG_NAME.get(color_255, 'noname'))


def convert_one(seg_filepath: str, labels: dict, dtype=np.int16) -> tuple:
    """Конвертирует один `.seg.nrrd` в массив меток проекта и NIfTI-матрицу.

    Память: подробные снимки (шаг 0,1-0,15 мм) дают маски на сотни миллионов
    вокселей, и прежняя версия держала одновременно исходный массив, маску
    int16, булевы маски сегментов и транспонированную копию — сервер убивал
    процесс. Теперь маска собирается в uint8 через таблицу перекодировки
    (по одному проходу на слой), транспонирование — без копии, и в файл
    маска пишется как uint8 (2_calc_intersections и 3_analyze_annotations
    читают любой целый тип).

    Возвращает:
        Кортеж `(seg3d, affine_ras, info)`.
    """
    segmentation = slicerio.read_segmentation(seg_filepath, skip_voxels=False)
    voxels = np.asarray(segmentation.pop('voxels'))
    multi_layer = voxels.ndim == 4  # ось 0 — слои (kinds: list domain domain domain)
    shape = voxels.shape[1:] if multi_layer else voxels.shape

    # Метки проекта не больше 40 — хватает uint8.
    work_dtype = np.uint8 if max(labels.values(), default=0) < 256 else dtype
    seg3d = np.zeros(shape, dtype=work_dtype)
    mapped, irrelevant, original_names = list(), list(), list()

    # Таблица «метка в файле -> метка проекта» для каждого слоя. Порядок
    # сегментов сохраняется: при совпадении метки побеждает последний, как раньше.
    luts = dict()
    for segment in segmentation.get('segments', []):
        seg_name, original_name = resolve_seg_name(segment)
        original_names.append(original_name)
        if seg_name not in labels:
            irrelevant.append(seg_name)
            continue
        layer = int(segment.get('layer', 0)) if multi_layer else 0
        luts.setdefault(layer, dict())[int(segment['labelValue'])] = labels[seg_name]
        mapped.append(seg_name)

    for layer, mapping in sorted(luts.items()):
        layer_voxels = voxels[layer] if multi_layer else voxels
        lut_size = max(int(layer_voxels.max()), max(mapping)) + 1
        lut = np.zeros(lut_size, dtype=work_dtype)
        for value, label in mapping.items():
            if value >= 0:
                lut[value] = label
        if np.issubdtype(layer_voxels.dtype, np.signedinteger) and layer_voxels.min() < 0:
            layer_voxels = np.clip(layer_voxels, 0, None)
        if not multi_layer:
            seg3d = lut[layer_voxels]          # один проход, без лишних масок
        else:
            values = lut[layer_voxels]
            np.copyto(seg3d, values, where=values > 0)
            del values
        del layer_voxels
    del voxels

    affine_ras = LPS_TO_RAS @ np.asarray(segmentation['ijkToLPS'], dtype=float)

    # Та же ориентация срезов, что и в 1_file_converter.py.
    # Транспонирование — представлением, без копии массива.
    if not CORRECT_XY_SLICES_IN_IMG3D:
        seg3d = np.transpose(seg3d, axes=(1, 0, 2))
        affine_ras = affine_ras[:, [1, 0, 2, 3]]

    info = {
        'nrrd_shape': str(tuple(shape)),
        'multi_layer': int(multi_layer),
        'spacing_mm': str(tuple(round(float(v), 4) for v in np.linalg.norm(affine_ras[:3, :3], axis=0))),
        'origin_ras': str(tuple(round(float(v), 3) for v in affine_ras[:3, 3])),
        'mapped_segments': ','.join(sorted(set(mapped))),
        'irrelevant_segments': ','.join(irrelevant),
        'original_segment_names': ','.join(original_names),
    }
    return seg3d, affine_ras, info


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description='Конвертация SEG.NRRD в NII.GZ без снимков (для 3_analyze_annotations.py).')
    parser.add_argument('--source', required=True,
                        help='Папка <разметчик>/<пациент>/*.seg.nrrd (результат export_annotations).')
    parser.add_argument('--output', required=True,
                        help='Куда сохранить <разметчик>/<пациент>/seg3d_filled.nii.gz.')
    parser.add_argument('--stage', type=int, default=2, choices=[1, 2, 3],
                        help='Тип разметки: 1 — зубы, 2 — импланты/коронки/штифты, 3 — диагнозы.')
    parser.add_argument('--overwrite', action='store_true',
                        help='Перезаписывать уже сконвертированные маски.')
    args = parser.parse_args(argv)

    if not os.path.isdir(args.source):
        print(f"!!! Не найдена папка: '{args.source}' !!!")
        return 1
    os.makedirs(args.output, exist_ok=True)

    labels = stage_labels(args.stage)
    start = time()
    rows = list()

    tasks = list()
    for marker_id in sorted(os.listdir(args.source)):
        marker_dirpath = os.path.join(args.source, marker_id)
        if not os.path.isdir(marker_dirpath) or marker_id.startswith(SKIP_DIRNAME_PREFIXES):
            continue
        for patient_id in sorted(os.listdir(marker_dirpath)):
            patient_dirpath = os.path.join(marker_dirpath, patient_id)
            if os.path.isdir(patient_dirpath) and not patient_id.startswith(SKIP_DIRNAME_PREFIXES):
                tasks.append((marker_id, patient_id, patient_dirpath))

    print(f'Папок пациентов: {len(tasks)}')

    for counter, (marker_id, patient_id, patient_dirpath) in enumerate(tasks, start=1):
        print(f'##### {counter}/{len(tasks)} {marker_id} / {patient_id} #####')
        row = {'marker_id': marker_id, 'patient_id': patient_id, 'status': '', 'note': ''}

        seg_files = find_seg_files(patient_dirpath)
        if not seg_files:
            row.update(status='no_seg_nrrd')
            rows.append(row)
            print('!!! Нет SEG.NRRD !!!')
            continue
        if len(seg_files) > 1:
            # Неоднозначно, какая разметка актуальная — не угадываем.
            row.update(status='several_seg_nrrd',
                       note='; '.join(os.path.relpath(f, patient_dirpath) for f in seg_files))
            rows.append(row)
            print(f'!!! Несколько SEG.NRRD, пропуск: {row["note"]} !!!')
            continue

        out_dirpath = os.path.join(args.output, marker_id, patient_id)
        out_filepath = os.path.join(out_dirpath, SEG3D_FILENAME)
        row['seg_nrrd'] = seg_files[0]
        if os.path.isfile(out_filepath) and not args.overwrite:
            row.update(status='exists')
            rows.append(row)
            continue

        try:
            seg3d, affine_ras, info = convert_one(seg_files[0], labels)
        except Exception as error:  # noqa: BLE001 — один битый файл не должен ронять пакет
            row.update(status='read_error', note=str(error))
            rows.append(row)
            print(f'!!! Ошибка чтения: {error} !!!')
            continue

        os.makedirs(out_dirpath, exist_ok=True)
        nib.save(nib.Nifti1Image(seg3d, affine=affine_ras, dtype=seg3d.dtype), out_filepath)
        del seg3d  # не держать маску пациента в памяти, пока читается следующий
        row.update(info)
        row['status'] = 'ok' if info['mapped_segments'] else 'ok_no_stage_segments'
        rows.append(row)
        print(f"ok: {info['mapped_segments'] or 'нет сегментов этапа'}"
              + (f" | лишние: {info['irrelevant_segments']}" if info['irrelevant_segments'] else ''))

    report_filepath = os.path.join(
        args.output, f"seg_only_conversion_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.csv")
    fieldnames = ['marker_id', 'patient_id', 'status', 'note', 'seg_nrrd', 'nrrd_shape',
                  'multi_layer', 'spacing_mm', 'origin_ras', 'mapped_segments',
                  'irrelevant_segments', 'original_segment_names']
    with open(report_filepath, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)

    counts = dict()
    for r in rows:
        counts[r['status']] = counts.get(r['status'], 0) + 1
    print('\nИтог:', ', '.join(f'{k}: {v}' for k, v in sorted(counts.items())))
    print(f"Отчёт: '{report_filepath}'")
    print(f'Готово за {round((time() - start) / 60.0, 2)} мин.')
    print(f'Дальше: python 3_analyze_annotations.py --stage {args.stage} '
          f'--source {args.output} --reports <папка для отчётов>')
    return 0


if __name__ == '__main__':
    sys.exit(main())