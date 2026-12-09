"""Таблицы цветов для разметки Владимира (шаг 1 из 2).

Для каждого пациента в ROOT_DIRPATH читает Segmentation.labels.csv
и пишет рядом _Segmentation.labels.txt — таблицу цветов для 3D Slicer.
Та же логика, что в 0_ctbl_creator.py, но без pandas (только стандартная
библиотека), поэтому запускается любым Python 3:

    python vlad_ctbl.py
"""

import csv
import os

ROOT_DIRPATH = r'D:\seg\vlad\Владимир'

created, skipped = 0, []
for patient in sorted(os.listdir(ROOT_DIRPATH)):
    patient_dir = os.path.join(ROOT_DIRPATH, patient)
    csv_path = os.path.join(patient_dir, 'Segmentation.labels.csv')
    if not os.path.isfile(csv_path):
        skipped.append(patient)
        continue
    txt_path = os.path.join(patient_dir, '_Segmentation.labels.txt')
    with open(csv_path, encoding='utf-8-sig', newline='') as src:
        rows = list(csv.reader(src))[1:]  # первая строка — заголовки
    with open(txt_path, 'w', encoding='utf-8', newline='\n') as dst:
        dst.write('# Color table file\n')
        for row in rows:
            if row:
                # Индекс, имя, R, G, B — как первые 5 столбцов в 0_ctbl_creator.py.
                dst.write(' '.join(row[:5]) + '\n')
    created += 1
    print(f'OK   {patient} ({len(rows)} строк)')

print(f'\nСоздано таблиц цветов: {created}')
if skipped:
    print('Без Segmentation.labels.csv (пропущены):', ', '.join(skipped))