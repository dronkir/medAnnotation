"""Перевод разметки Владимира в .seg.nrrd без 3D Slicer.

Делает то же, что 0_seg_nrrd_creator.py в Slicer, но обычным Python:
для каждого пациента берёт маску Segmentation.nrrd (labelmap) и таблицу
меток Segmentation.labels.csv (номер метки, имя, цвет) и пишет рядом
Segmentation.seg.nrrd — тот формат, который принимает платформа
и читает пайплайн (1_file_converter.py через slicerio).

Запуск (нужен пакет slicerio, он есть в requirements.txt пайплайна):

    python vlad_to_seg.py                       # все пациенты
    python vlad_to_seg.py --only Бойцов          # проверить на одном
    python vlad_to_seg.py --root D:\\другая\\папка

Пациенты, у которых .seg.nrrd уже есть, пропускаются — скрипт можно
перезапускать после сбоя.
"""

import argparse
import csv
import os
import sys
import time

import numpy as np
import nrrd
import slicerio

DEFAULT_ROOT = r'D:\seg\vlad\Владимир'
MASK = 'Segmentation.nrrd'
LABELS = 'Segmentation.labels.csv'
OUT = 'Segmentation.seg.nrrd'


def read_labels(csv_path):
    """{номер метки: (имя, (r, g, b) в долях 0..1)} из Segmentation.labels.csv."""
    labels = {}
    with open(csv_path, encoding='utf-8-sig', newline='') as fh:
        for row in csv.DictReader(fh):
            value = int(row['LabelValue'])
            rgb = tuple(int(row[c]) / 255.0 for c in ('Color_R', 'Color_G', 'Color_B'))
            labels[value] = (row['Name'], rgb)
    return labels


def ijk_to_lps(header):
    """Матрица 4x4 IJK -> LPS из заголовка NRRD."""
    directions = np.array(header['space directions'], dtype=float)  # строка = ось
    origin = np.array(header['space origin'], dtype=float)
    space = header.get('space', 'left-posterior-superior').lower()
    if space in ('right-anterior-superior', 'ras'):
        flip = np.array([-1.0, -1.0, 1.0])
        directions = directions * flip
        origin = origin * flip
    elif space not in ('left-posterior-superior', 'lps'):
        raise ValueError(f'неподдерживаемая система координат: {space}')
    m = np.eye(4)
    m[0:3, 0:3] = directions.T   # столбец = ось
    m[0:3, 3] = origin
    return m


def convert(patient_dir):
    voxels, header = nrrd.read(os.path.join(patient_dir, MASK))
    if voxels.ndim != 3:
        raise ValueError(f'ожидалась 3D-маска, а у неё {voxels.ndim} измерения')
    labels = read_labels(os.path.join(patient_dir, LABELS))

    present = [int(v) for v in np.unique(voxels) if v != 0]
    unknown = [v for v in present if v not in labels]
    if unknown:
        raise ValueError(f'в маске есть метки без строки в labels.csv: {unknown}')

    if voxels.max() < 256:
        voxels = voxels.astype(np.uint8, copy=False)

    segments = []
    for value in present:
        name, rgb = labels[value]
        segments.append({
            'id': f'Segment_{value}',
            'name': name,
            'color': rgb,
            'labelValue': value,
            'layer': 0,
        })

    slicerio.write_segmentation(os.path.join(patient_dir, OUT), {
        'voxels': voxels,
        'ijkToLPS': ijk_to_lps(header),
        'segments': segments,
        'containedRepresentationNames': ['Binary labelmap'],
        'masterRepresentation': 'Binary labelmap',
    })
    return len(segments)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', default=DEFAULT_ROOT)
    parser.add_argument('--only', default=None, help='обработать только пациентов, в имени которых есть эта строка')
    args = parser.parse_args()

    started = time.time()
    done, skipped, errors = 0, 0, []
    patients = sorted(p for p in os.listdir(args.root) if os.path.isdir(os.path.join(args.root, p)))
    if args.only:
        patients = [p for p in patients if args.only.lower() in p.lower()]

    for n, patient in enumerate(patients, 1):
        patient_dir = os.path.join(args.root, patient)
        prefix = f'[{n}/{len(patients)}] {patient}'
        if os.path.exists(os.path.join(patient_dir, OUT)):
            print(f'{prefix}: .seg.nrrd уже есть, пропускаю')
            skipped += 1
            continue
        if not os.path.exists(os.path.join(patient_dir, MASK)) or not os.path.exists(os.path.join(patient_dir, LABELS)):
            print(f'{prefix}: ОШИБКА нет {MASK} или {LABELS}')
            errors.append(patient)
            continue
        t = time.time()
        try:
            count = convert(patient_dir)
        except Exception as exc:  # noqa: BLE001 — один пациент не должен ронять остальных
            print(f'{prefix}: ОШИБКА {exc}')
            errors.append(patient)
            # Не оставлять полузаписанный файл: иначе повторный запуск его пропустит.
            partial = os.path.join(patient_dir, OUT)
            if os.path.exists(partial):
                os.remove(partial)
            continue
        size_mb = os.path.getsize(os.path.join(patient_dir, OUT)) / 1024 ** 2
        print(f'{prefix}: OK, сегментов {count}, {size_mb:.1f} МБ, {time.time() - t:.0f} с')
        done += 1

    print(f'\nСоздано: {done}, пропущено (уже было): {skipped}, ошибок: {len(errors)}')
    if errors:
        print('С ошибками:', ', '.join(errors))
    print(f'Время: {(time.time() - started) / 60:.1f} мин.')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())