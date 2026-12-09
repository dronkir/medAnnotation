"""Модуль для конвертации 3D снимков и 3D разметок
из формата 3dSlicer'а (dicom, seg.nrrd) в формат numpy (nii.gz).
"""

import os
from datetime import datetime
from time import time

import cc3d
import nibabel as nib
import numpy as np
import pandas as pd
import slicerio

# Импорт из локальных скриптов.
# Импортируем явно, а не через `*`: раньше в скрипт протаскивалось всё
# содержимое functions.py, и переименование там ломало конвертацию молча.
from constants import (
    CORRECT_XY_SLICES_IN_IMG3D,
    DICOM_PARENT_DIRPATH,
    IMG3D_FILENAME,
    IMG3D_PARENT_DIRPATH,
    NRRD_PARENT_DIRPATH,
    REPORTS_DIRPATH,
    SEG3D_FILENAME,
    SEG3D_PARENT_DIRPATH,
    SEG_COLOR_TO_ORIGINAL_SEG_NAME,
    SEG_COLOR_TO_SEG_NAME,
    validate_config,
)
from functions import (
    create_labels_dict,
    dicom_to_nifti,
    normalize_text,
    print_tree,
    transpose_xy_in_array3d,
)

##############################
# Вспомогательные переменные #
##############################
current_datetime = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
dtype = np.int16
start_time = time()

# Проверить конфигурацию до начала работы: опечатка в пути должна
# всплывать сразу, а не через часы конвертации на записи отчёта.
validate_config('1_file_converter')

# Директории для результатов создать заранее,
# чтобы скрипт не падал на записи отчёта после часов расчётов.
os.makedirs(IMG3D_PARENT_DIRPATH, exist_ok=True)
os.makedirs(SEG3D_PARENT_DIRPATH, exist_ok=True)
os.makedirs(REPORTS_DIRPATH, exist_ok=True)


#####################################################
# Вывод структуры директорий с файлами DICOM и NRRD #
#####################################################
print(f"DICOM dir path: '{DICOM_PARENT_DIRPATH}'")
print('DICOM dir structure:')
print_tree(
    dirpath=DICOM_PARENT_DIRPATH,
    max_depth=1,
    max_items_per_level=30)
print()

print(f"NRRD dir path: '{NRRD_PARENT_DIRPATH}'")
print('NRRD dir structure:')
print_tree(
    dirpath=NRRD_PARENT_DIRPATH,
    max_depth=2,
    max_items_per_level=10)
print()


##############################
# Маппинг разметок и снимков #
##############################

# Проверить, что для каждой разметки (файл NRRD)
# есть директория со снимком челюсти (набор файлов DICOM)
dicom_dirnames = sorted(os.listdir(DICOM_PARENT_DIRPATH))
print(f'DICOM dirs count: {len(dicom_dirnames)}')

# Нормализованные имена директорий DICOM считаем один раз:
# внутри двойного цикла это давало квадратичную нагрузку.
dicom_dirnames_normalized = [normalize_text(i) for i in dicom_dirnames]

dicom_to_nrrd_list = list()
for marker_id in os.listdir(NRRD_PARENT_DIRPATH):
    for nrrd_dirname in os.listdir(os.path.join(NRRD_PARENT_DIRPATH, marker_id)):
        if not nrrd_dirname.startswith('_del_'):  # проверен ли врачём? не в чёрном ли списке?
            nrrd_dirname_normalized = normalize_text(nrrd_dirname)
            is_dicom = [nrrd_dirname_normalized == i for i in dicom_dirnames_normalized]
            dicom_dirnames_count = sum(is_dicom)
            dicom_to_nrrd_list.append({
                'marker_id': marker_id,
                'nrrd_dirname': nrrd_dirname,
                'is_dicom': any(is_dicom),
                'dicom_dirnames_count': dicom_dirnames_count})
            # print(f"{any(is_dicom)}: {marker_id} & {nrrd_dirname}")
dicom_to_nrrd_df = pd.DataFrame(dicom_to_nrrd_list)

# Показать случаи, когда для разметки не найден снимок.
no_dicom = dicom_to_nrrd_df.loc[~dicom_to_nrrd_df['is_dicom']]['nrrd_dirname'].tolist()
print(f"No DICOM for NRRD: {no_dicom}")

# Если есть такие случаи, то надо проверить
# и актуализировать директории с NRRD/DICOM.


###################
# Обработка DICOM #
###################

# Конвертировать DICOM в NII.GZ.
# Ресайзинг не делать.
iter_counter = 1
iter_total_count = len(dicom_dirnames)
dicom_errors_list = list()
for dicom_dirname in dicom_dirnames:
    print(f'##### {iter_counter}/{iter_total_count} {dicom_dirname} #####')
    dicom_dirpath = os.path.join(DICOM_PARENT_DIRPATH, dicom_dirname)
    img3d_dirpath = os.path.join(IMG3D_PARENT_DIRPATH, dicom_dirname)
    # Один битый набор DICOM не должен обрывать пакетную обработку:
    # фиксируем ошибку и идём дальше.
    try:
        dicom_to_nifti(
            input_data_path=dicom_dirpath,
            output_data_path=img3d_dirpath,
            scale_img3d=False,
            transpose_xy=CORRECT_XY_SLICES_IN_IMG3D)
    except Exception as error:  # noqa: BLE001 - один битый набор не должен рвать батч
        print(f'!!! DICOM conversion failed: {error} !!!')
        dicom_errors_list.append({
            'dicom_dirname': dicom_dirname,
            'error': str(error)})
    iter_counter += 1
    print()

# Вывести структуру директории с обработанными 3Д снимками.
print(f"IMG3D dir path: '{IMG3D_PARENT_DIRPATH}'")
print('IMG3D dir structure:')
print_tree(
    dirpath=IMG3D_PARENT_DIRPATH,
    max_depth=1,
    max_items_per_level=30)
print()


##################
# Обработка NRRD #
##################

# Обрабатывать сегменты только 2-го этапа (импланты и пр.).
labels2 = create_labels_dict(teeth=False, implants=True, diseases=False)
labels2.pop('background')

# Пути к директориям с файлами NRRD.
nrrd_dirpaths = []
for d1 in [d for d in os.listdir(NRRD_PARENT_DIRPATH) if os.path.isdir(os.path.join(NRRD_PARENT_DIRPATH, d)) and not d.startswith('archive')]:
    for d2 in [d for d in os.listdir(os.path.join(NRRD_PARENT_DIRPATH, d1)) if os.path.isdir(os.path.join(NRRD_PARENT_DIRPATH, d1, d))]:
        if not d2.startswith('_del_'):  # проверен ли врачём? не в чёрном ли списке?
            nrrd_dirpaths.append(os.path.join(NRRD_PARENT_DIRPATH, d1, d2))
nrrd_dirpaths.sort()

nrrd_dirpaths_str = ('\n').join(nrrd_dirpaths)
msg = f'{len(nrrd_dirpaths)} dirs with NRRD: \n{nrrd_dirpaths_str}'
print(msg)

# Пути ко всем ранее обработанным DICOM.
img3d_dirpaths = sorted([
    os.path.join(IMG3D_PARENT_DIRPATH, i)
    for i in os.listdir(IMG3D_PARENT_DIRPATH)])
print('img3d count:', len(img3d_dirpaths))

# Нормализованные пути считаем один раз (см. комментарий выше).
img3d_dirpaths_normalized = [normalize_text(i) for i in img3d_dirpaths]

# Обработать каждый файл с разметкой, собрать статистику.
seg_labels_mapping_list = list()
seg_labels_count_list = list()
iter_counter = 1
iter_total_count = len(nrrd_dirpaths)
for nrrd_dirpath in nrrd_dirpaths[ : ]:

    print(f'##### {iter_counter}/{iter_total_count} {nrrd_dirpath} #####')
    # Счётчик увеличиваем сразу: раньше он не увеличивался на ветках
    # с `continue`, и прогресс в консоли врал.
    iter_counter += 1

    # Извлечь идентификатор разметчика и идентификатор пациента.
    marker_id = nrrd_dirpath.split(os.sep)[-2]
    patient_id = nrrd_dirpath.split(os.sep)[-1]

    # Проверить существование SEG.NRRD с разметкой.
    nrrd_exists = False
    nrrd_filename = None
    nrrd_filepath = None
    for dirpath, _dirnames, filenames in os.walk(nrrd_dirpath):
        for f in filenames:
            if f.endswith('.seg.nrrd'):
                nrrd_exists = True
                # Найти путь к файлу формата *.seg.nrrd.
                nrrd_filename = f
                nrrd_filepath = os.path.join(dirpath, f)
    if not nrrd_exists:
        print(f'!!! No SEG.NRRD in {nrrd_dirpath} !!!')

    # Проверить существование обработанного
    # 3Д снимка (NII.GZ) для разметки.
    # ВАЖНО: переменные инициализируются до `if`, иначе при отсутствии
    # SEG.NRRD скрипт падал с NameError на проверке `if not img3d_exists`.
    is_img3d = list()
    img3d_exists = False
    if nrrd_exists:
        patient_id_normalized = normalize_text(patient_id)
        is_img3d = [i.endswith(patient_id_normalized) for i in img3d_dirpaths_normalized]
        img3d_exists = any(is_img3d)
        if not img3d_exists:
            print(f'!!! No NII.GZ for {patient_id} !!!')

    # Если файл с разметкой или со снимком не найден,
    # то перейти к следующему пациенту.
    if (not nrrd_exists) or (not img3d_exists):
        # Предварительно собрать статистику.
        seg_labels_mapping = {
            'nrrd_dirpath': nrrd_dirpath,
            'marker_id': marker_id,
            'patient_id': patient_id,
            'nrrd_exists': int(nrrd_exists),
            'img3d_exists': int(img3d_exists),
            'labels': dict(),
            'irrelevant_seg_names': list(),
            'original_seg_names': list(),
            'labels_count': 0,
            'seg3d_shape': (0, 0, 0),
            'img3d_shape': (0, 0, 0)}
        seg_labels_mapping_list.append(seg_labels_mapping)
        continue

    # Прочитать файл с разметкой.
    segmentation = slicerio.read_segmentation(nrrd_filepath, skip_voxels=False)

    # Извлечь 3D массив с пикселями.
    seg3d_nrrd = segmentation['voxels'].astype(dtype)

    # Создать 3D np.ndarray из нулей.
    # Это будет основой для итогового массива с масками сегментов.
    seg3d_shape = seg3d_nrrd.shape
    seg3d = np.zeros(seg3d_shape).astype(dtype)
    print(seg3d_shape)

    # Извлечь метаданные о размеченных сегментах.
    segments_meta = segmentation['segments']
    print(f'Segments count = {len(segments_meta)}')

    # Найти соответствие между метками в NRRD
    # и метками из специального словаря.
    seg_labels_mapping = dict()  # начать сбор статистики
    seg_labels_mapping['nrrd_dirpath'] = nrrd_dirpath
    seg_labels_mapping['marker_id'] = marker_id
    seg_labels_mapping['patient_id'] = patient_id
    seg_labels_mapping['nrrd_exists'] = int(nrrd_exists)
    seg_labels_mapping['img3d_exists'] = int(img3d_exists)
    seg_labels_mapping['labels'] = dict()
    seg_labels_mapping['irrelevant_seg_names'] = list()  # на случай, если будут сегменты не 2-го этапа
    # Исходные имена сегментов сохраняем отдельно: в маску вкладка попадает
    # как штифт, и без этого списка решение уже не пересмотреть.
    seg_labels_mapping['original_seg_names'] = list()
    for seg in segments_meta:

        # Получить имя сегмента из метаданных.
        seg_name = seg['name']  # будет пустая строка, если в 3dSlicer'е использовалась кириллица
        if seg_name == '':
            # Попытаться определить имя сегмента по его цвету.
            seg_color = seg['color']  # RGB каналы в диапазоне от 0 до 1
            seg_color_255 = tuple(int(round(i * 255, 0)) for i in seg_color)  # RGB каналы в диапазоне от 0 до 255
            seg_name = SEG_COLOR_TO_SEG_NAME.get(seg_color_255, 'noname')
            seg_labels_mapping['original_seg_names'].append(
                SEG_COLOR_TO_ORIGINAL_SEG_NAME.get(seg_color_255, 'noname'))
        else:
            seg_labels_mapping['original_seg_names'].append(seg_name)

        # Если имя сегмента релевантно,
        # то найти соответствие меток
        # из двух источников (NRRD и словарь).
        if seg_name in labels2:
            # Получить метку сегмента из метаданных, хранящихся в файле NRRD.
            seg_label_from_nrrd = dtype(seg['labelValue'])
            # Получить метку сегмента из специального словаря.
            seg_label_from_dict = dtype(labels2[seg_name])
            print(f'{seg_name}: {seg_label_from_nrrd} ---> {seg_label_from_dict}')
            # Сохранить соответствие меток.
            seg_labels_mapping['labels'].setdefault(seg_name, dict())
            seg_labels_mapping['labels'][seg_name].setdefault('seg_label_from_nrrd', list())
            seg_labels_mapping['labels'][seg_name].setdefault('seg_label_from_dict', list())
            seg_labels_mapping['labels'][seg_name]['seg_label_from_nrrd'].append(seg_label_from_nrrd)
            seg_labels_mapping['labels'][seg_name]['seg_label_from_dict'].append(seg_label_from_dict)

        # Если имя сегмента нерелевантно,
        # то запомнить этот сегмент.
        else:
            seg_labels_mapping['irrelevant_seg_names'].append(seg_name)
            print(f'!!! \'{seg_name}\' is irrelevant segment name !!!')

    seg_labels_mapping['labels_count'] = len(seg_labels_mapping['labels'])

    # Разметить сегменты.
    if seg_labels_mapping['labels']:
        for k, v in seg_labels_mapping['labels'].items():
            labels_from_nrrd = v['seg_label_from_nrrd']  # нужны все метки
            label_from_dict = v['seg_label_from_dict'][0]  # нужна только одна метка
            seg3d[np.isin(seg3d_nrrd, labels_from_nrrd)] = label_from_dict
            print(f'{k}: {v} ---> Ok')
    else:
        # Если релевантные сегменты не найдены,
        # то итоговая маска seg3d будет содержать
        # только пиксели фона (нули).
        print('!!! No segments !!!')

    # Сохранить итоговую разметку в файл формата *.nii.gz.
    # Ресайзинг не делать.
    # Предварительно найти матрицу аффинных пребразований.
    # Взять её из уже созданного файла *.nii.gz со снимком челюсти.
    # (Матрица также есть в segmentation['ijkToLPS'],
    # но она отличается знаками (+ или -) перед некоторыми элементами.)
    img3d_dirpath = next(
        dirpath for dirpath, select in zip(img3d_dirpaths, is_img3d) if select)
    img3d_filepath = os.path.join(img3d_dirpath, IMG3D_FILENAME)
    img3d_nifti = nib.load(img3d_filepath)
    affine3d = img3d_nifti.affine
    # Конвертировать маску в формат nifti.
    # Опционально транспонировать горизонтальные срезы в маске.
    seg3d_nifti = nib.Nifti1Image(
        transpose_xy_in_array3d(seg3d) if not CORRECT_XY_SLICES_IN_IMG3D else seg3d,  # транспонирование слоёв
        affine=affine3d,
        dtype=dtype)
    # Сохранить маску в файл.
    seg3d_dirpath = os.path.join(SEG3D_PARENT_DIRPATH, marker_id, patient_id)
    seg3d_filepath = os.path.join(seg3d_dirpath, SEG3D_FILENAME)
    os.makedirs(seg3d_dirpath, exist_ok=True)
    nib.save(seg3d_nifti, seg3d_filepath)
    print('Seg3d saved.')

    # Подсчитать кол-во частей в каждом сегменте.
    if seg_labels_mapping['labels']:

        for k, v in seg_labels_mapping['labels'].items():

            # Подсчёт на основе кол-ва сегментов в NRRD файле.
            count_from_nrrd = len(v['seg_label_from_nrrd'])

            # Подсчёт на основе анализа связанных компонент
            # в итоговой маске сегмента (которая сохраняется в NIFTI).
            seg_label_i = v['seg_label_from_dict'][0]  # метка должна соответствовать итоговой маске NIFTI
            seg3d_bynary_i = (seg3d == seg_label_i).astype(int)
            cc = cc3d.connected_components(seg3d_bynary_i, connectivity=26)
            cc_stats = cc3d.statistics(cc)
            count_from_nifti = len(cc_stats['centroids']) - 1  # не учитывать компоненту фона

            # Сохранение статистики по кол-ву частей.
            seg_labels_count_list.append({
                'marker_id': marker_id,
                'patient_id': patient_id,
                'seg_name': k,
                'count_from_nrrd': count_from_nrrd,
                'count_from_nifti': count_from_nifti
            })

    # Сохранить инф-цию о размере массивов.
    seg_labels_mapping['seg3d_shape'] = seg3d_shape
    # Форму снимка берём из заголовка NIFTI: get_fdata() читает весь объём
    # в float64 и на больших снимках съедает гигабайты памяти впустую.
    seg_labels_mapping['img3d_shape'] = img3d_nifti.shape

    # Сохранить соответствие меток для файла.
    seg_labels_mapping_list.append(seg_labels_mapping)

    print()

# Вывести структуру директории с обработанными 3Д масками.
print(f"SEG3D dir path: '{SEG3D_PARENT_DIRPATH}'")
print('SEG3D dir structure:')
print_tree(
    dirpath=SEG3D_PARENT_DIRPATH,
    max_depth=2,
    max_items_per_level=10)
print()

# Соответствие меток из NRRD меткам из словаря с лейблами.
seg_labels_mapping_df = pd.DataFrame(seg_labels_mapping_list)
seg_labels_mapping_df['shapes_are_equal'] = \
    (seg_labels_mapping_df['seg3d_shape'] == seg_labels_mapping_df['img3d_shape']).astype(int)

seg_labels_count_df = pd.DataFrame(seg_labels_count_list)
dicom_errors_df = pd.DataFrame(dicom_errors_list)

seg_labels_mapping_filepath = os.path.join(
    REPORTS_DIRPATH, f'labels_mapping_{current_datetime}.xlsx')

# Раньше статистика по кол-ву частей сегмента (seg_labels_count_list)
# собиралась, но никуда не сохранялась. Пишем её отдельным листом.
with pd.ExcelWriter(seg_labels_mapping_filepath, engine='openpyxl') as writer:
    seg_labels_mapping_df.to_excel(writer, sheet_name='labels_mapping', index=False)
    if not seg_labels_count_df.empty:
        seg_labels_count_df.to_excel(writer, sheet_name='segments_parts_count', index=False)
    if not dicom_errors_df.empty:
        dicom_errors_df.to_excel(writer, sheet_name='dicom_errors', index=False)

print(f"Segment stats saved to: \'{seg_labels_mapping_filepath}\'")

# Необходимо собранную статистику проанализировать на:
# - совпадение размеров массива с разметкой и массива со снимком,
# - наличие файлов NRRD без сегментов 2-го этапа,
# - наличие файлов NRRD с сегментами не 2-го этапа.

# Несовпадение размера массивов - косвенно показывает,
# что маска сделана для другого снимка.
# Проблемные разметки необходимо или исправить или удалить.
# Пока можно в начале имени каждой директории с проблемной
# разметкой поставить знак нижнего подчеркивания.

elapsed_time = time() - start_time
print(f"Files converted within {round(elapsed_time / 60.0, 2)} minute(s).")
