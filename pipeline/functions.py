import os
import numpy as np
import pandas as pd
import pydicom
import dicom2nifti
import nibabel as nib
import joblib
import re
import unicodedata
import gc

from collections import OrderedDict
from typing import Union, Tuple, List
from copy import deepcopy
from skimage.transform import resize
from scipy.ndimage import map_coordinates
from time import time
from openpyxl import load_workbook, Workbook
from openpyxl.styles import PatternFill


def print_tree(
        dirpath: str,
        max_depth: int = 10,
        max_items_per_level: int = 10) -> None:
    """Выводит древовидную структуру директории.

    Аргументы:
        dirpath: Путь к корневой директории.
        max_depth: Максимальная глубина обхода. Значение 0 выводит только корень,
            1 — корень и его прямые потомки. Если None, глубина не ограничена.
        max_items_per_level: Максимальное количество отображаемых элементов на каждом уровне.
            Если None, все элементы выводятся без ограничений.

    Возвращает:
        None. Функция выводит дерево директории в стандартный поток вывода.
    """

    if not os.path.isdir(dirpath):
        print(f"Error: '{dirpath}' is not a directory.")
        return

    # Выводим имя корневой директории
    root_name = os.path.basename(dirpath) or dirpath
    print(root_name)

    # Рекурсивный обход содержимого.
    _print_tree_recursive(dirpath, max_depth, max_items_per_level, prefix='', current_depth=1)


def _print_tree_recursive(
        dirpath: str,
        max_depth: int,
        max_items_per_level: int,
        prefix: str,
        current_depth: int) -> None:
    """Рекурсивно выводит содержимое директории в виде дерева.

    Аргументы:
        dirpath: Путь к директории, содержимое которой нужно вывести.
        max_depth: Максимальная глубина обхода. Если None, глубина не ограничена.
        max_items_per_level: Максимальное количество отображаемых элементов на каждом уровне.
            Если None, все элементы выводятся без ограничений.
        prefix: Строковый префикс для отступов и соединительных символов текущего уровня.
        current_depth: Текущая глубина рекурсивного обхода.

    Возвращает:
        None. Функция выводит элементы директории в стандартный поток вывода.
    """

    if max_depth is not None and current_depth > max_depth:
        return

    try:
        entries = list(os.scandir(dirpath))
    except PermissionError:
        print(f"{prefix}[Permission denied]")
        return

    # Сортируем записи по имени.
    entries.sort(key=lambda e: e.name)

    original_len = len(entries)
    if max_items_per_level is not None and original_len > max_items_per_level:
        entries = entries[:max_items_per_level]
        truncated = True
    else:
        truncated = False

    for i, entry in enumerate(entries):
        is_last = (i == len(entries) - 1) and not truncated
        connector = "└── " if is_last else "├── "
        print(f"{prefix}{connector}{entry.name}")

        if entry.is_dir() and (max_depth is None or current_depth < max_depth):
            new_prefix = prefix + ("    " if is_last else "│   ")
            _print_tree_recursive(entry.path, max_depth, max_items_per_level,
                                  new_prefix, current_depth + 1)

    if truncated:
        remaining = original_len - max_items_per_level
        print(f"{prefix}└── ... (and {remaining} more items)")


def normalize_text(text: str) -> str:
    """Приводит текст к нормальной форме.

    Аргументы:
        text: Исходная строка для нормализации.

    Возвращает:
        Нормализованную строку: в нижнем регистре, без пробелов по краям,
        с унифицированными разделителями и Unicode-символами.
    """

    # Первичная обработка текста.
    text_normalized = text \
        .lower() \
        .strip()

    # Заменить ряд символов на нижнее подчеркивание.
    text_normalized = text_normalized \
        .replace(' ', '_') \
        .replace('.', '_') \
        .replace('-', '_') \
        .replace("'", "_") \
        .replace('\'', '_') \
        .replace('"', '_') \
        .replace('«', '_') \
        .replace('»', '_')

    # Избавиться от длинных последовательностей нижних подчеркиваний.
    text_normalized = re.sub(r'_+', '_', text_normalized)

    # Удаление временнОй метки (напр. '20250621T145935Z')
    # и всех последующих символов - м.б. полезно
    # при обработке имени директории на google drive.
    re_pattern = r'_?-?\d{8}[Tt]\d{6}[Zz].*'
    text_normalized = re.sub(re_pattern, '', text_normalized)

    # Заменить все составные (расширенные) символы
    # на соответствующие простые предкомбинированные символы
    # с помощью нормализации Unicode формы NFC.
    # Например:
    # 'й' (U+0438 + U+0306) → 'й' (U+0439)
    # 'ё' (U+0435 + U+0308) → 'ё' (U+0451)
    text_normalized = unicodedata.normalize('NFC', text_normalized)

    # Удалить подчеркивание в начале/конце текста.
    # text_normalized = re.sub(r'^_+', '', text_normalized)
    # text_normalized = re.sub(r'_+$', '', text_normalized)

    return text_normalized


def create_labels_dict(
        teeth: bool = True,
        implants: bool = True,
        diseases: bool = True) -> dict:
    """Создает словарь с парами 'имя сегмента' - 'метка сегмента'.

    Аргументы:
        teeth: Добавлять ли метки зубов.
        implants: Добавлять ли метки имплантов и связанных конструкций.
        diseases: Добавлять ли метки заболеваний.

    Возвращает:
        Словарь, где ключи — имена сегментов, а значения — целочисленные метки.
    """

    # Для фона используем метку 0,
    # для остальных сегментов - последовательные
    # натуральные числа, начиная с 1.
    labels_dict = dict()
    labels_dict['background'] = int(0)

    # Зубы (этап работ №1).
    if teeth:
        teeth_counter = 1
        for i in range(1, 5):
            for j in range(1, 9):
                labels_dict[f'tooth_{i}{j}'] = int(teeth_counter)  # labels need ints as values
                teeth_counter += 1

    # Импланты (этап работ №2).
    if implants:
        labels_dict['implant'] = 33
        labels_dict['koronka'] = 34
        labels_dict['shtift'] = 35
        # labels_dict['vkladka'] = 36

    # Заболевания (этап работ №3).
    if diseases:
        labels_dict['granulema'] = 36
        labels_dict['karies'] = 37
        labels_dict['parodontit'] = 38
        labels_dict['periodontit'] = 39
        labels_dict['resorbcii'] = 40

    # TODO: добавить новые сегменты,
    # когда в них возникнет необходимость.

    return labels_dict


def resize_segmentation(segmentation, new_shape, order=3):
    """Изменяет размер сегментационной маски без артефактов интерполяции.

    Основано на реализации batchgenerators:
    https://github.com/MIC-DKFZ/batchgenerators/blob/master/batchgenerators/augmentations/utils.py

    При `order > 0` маска временно преобразуется в one-hot представление,
    масштабируется и переводится обратно в карту меток, чтобы избежать появления
    промежуточных классов.

    Аргументы:
        segmentation: Исходная сегментационная маска в виде массива меток.
        new_shape: Целевая форма маски; должна иметь ту же размерность, что и
            `segmentation`.
        order: Порядок интерполяции, совместимый со `skimage.transform.resize`.

    Возвращает:
        Сегментационную маску формы `new_shape` с сохранением исходного dtype.
    """

    tpe = segmentation.dtype
    assert len(segmentation.shape) == len(new_shape), "new shape must have same dimensionality as segmentation"
    if order == 0:
        return resize(segmentation.astype(float), new_shape, order, mode="edge", clip=True, anti_aliasing=False).astype(tpe)
    else:
        reshaped = np.zeros(new_shape, dtype=segmentation.dtype)

        unique_labels = np.sort(pd.unique(segmentation.ravel()))
        for i, c in enumerate(unique_labels):
            mask = segmentation == c
            reshaped_multihot = resize(mask.astype(float), new_shape, order, mode="edge", clip=True, anti_aliasing=False)
            reshaped[reshaped_multihot >= 0.5] = c
        return reshaped


def resample_data_or_seg(data: np.ndarray, new_shape: Union[Tuple[float, ...], List[float], np.ndarray],
                         is_seg: bool = False, axis: Union[None, int] = None, order: int = 3,
                         do_separate_z: bool = False, order_z: int = 0, dtype_out = None):
    """Ресэмплирует изображение или сегментацию к новой пространственной форме.

    Основано на реализации nnU-Net:
    https://github.com/MIC-DKFZ/nnUNet/blob/master/nnunetv2/preprocessing/resampling/default_resampling.py

    Аргументы:
        data: Входной массив формы `(c, x, y, z)`, где `c` — количество каналов.
        new_shape: Целевая пространственная форма `(x, y, z)` без оси каналов.
        is_seg: Если `True`, данные обрабатываются как сегментационная маска.
        axis: Номер анизотропной оси при раздельном ресэмплинге по z.
        order: Порядок интерполяции для основных пространственных осей.
        do_separate_z: Если `True`, анизотропная ось ресэмплируется отдельно.
        order_z: Порядок интерполяции по анизотропной оси; используется только
            при `do_separate_z=True`.
        dtype_out: dtype выходного массива. Если не задан, используется dtype
            входного массива.

    Возвращает:
        Ресэмплированный массив формы `(c, *new_shape)` или исходный массив,
        если пространственная форма не изменилась.
    """

    assert data.ndim == 4, "data must be (c, x, y, z)"
    assert len(new_shape) == data.ndim - 1

    if is_seg:
        resize_fn = resize_segmentation
        kwargs = OrderedDict()
    else:
        resize_fn = resize
        kwargs = {'mode': 'edge', 'anti_aliasing': False}
    shape = np.array(data[0].shape)
    new_shape = np.array(new_shape)
    if dtype_out is None:
        dtype_out = data.dtype
    reshaped_final = np.zeros((data.shape[0], *new_shape), dtype=dtype_out)
    if np.any(shape != new_shape):
        data = data.astype(float, copy=False)
        if do_separate_z:
            # print("separate z, order in z is", order_z, "order inplane is", order)
            assert axis is not None, 'If do_separate_z, we need to know what axis is anisotropic'
            if axis == 0:
                new_shape_2d = new_shape[1:]
            elif axis == 1:
                new_shape_2d = new_shape[[0, 2]]
            else:
                new_shape_2d = new_shape[:-1]

            for c in range(data.shape[0]):
                tmp = deepcopy(new_shape)
                tmp[axis] = shape[axis]
                reshaped_here = np.zeros(tmp)
                for slice_id in range(shape[axis]):
                    if axis == 0:
                        reshaped_here[slice_id] = resize_fn(data[c, slice_id], new_shape_2d, order, **kwargs)
                    elif axis == 1:
                        reshaped_here[:, slice_id] = resize_fn(data[c, :, slice_id], new_shape_2d, order, **kwargs)
                    else:
                        reshaped_here[:, :, slice_id] = resize_fn(data[c, :, :, slice_id], new_shape_2d, order, **kwargs)
                if shape[axis] != new_shape[axis]:

                    # The following few lines are blatantly copied and modified from sklearn's resize()
                    rows, cols, dim = new_shape[0], new_shape[1], new_shape[2]
                    orig_rows, orig_cols, orig_dim = reshaped_here.shape

                    # align_corners=False
                    row_scale = float(orig_rows) / rows
                    col_scale = float(orig_cols) / cols
                    dim_scale = float(orig_dim) / dim

                    map_rows, map_cols, map_dims = np.mgrid[:rows, :cols, :dim]
                    map_rows = row_scale * (map_rows + 0.5) - 0.5
                    map_cols = col_scale * (map_cols + 0.5) - 0.5
                    map_dims = dim_scale * (map_dims + 0.5) - 0.5

                    coord_map = np.array([map_rows, map_cols, map_dims])
                    if not is_seg or order_z == 0:
                        reshaped_final[c] = map_coordinates(reshaped_here, coord_map, order=order_z, mode='nearest')[None]
                    else:
                        unique_labels = np.sort(pd.unique(reshaped_here.ravel()))  # np.unique(reshaped_data)
                        for i, cl in enumerate(unique_labels):
                            reshaped_final[c][np.round(
                                map_coordinates((reshaped_here == cl).astype(float), coord_map, order=order_z,
                                                mode='nearest')) > 0.5] = cl
                else:
                    reshaped_final[c] = reshaped_here
        else:
            # print("no separate z, order", order)
            for c in range(data.shape[0]):
                reshaped_final[c] = resize_fn(data[c], new_shape, order, **kwargs)
        return reshaped_final
    else:
        # print("no resampling necessary")
        return data

def get_scale_factor(
        pxl_count: int,
        target_pxl_count: int = 300) -> float:
    """Рассчитывает коэффициент масштабирования для одного измерения.

    Аргументы:
        pxl_count: Текущее количество пикселей в измерении.
        target_pxl_count: Целевое количество пикселей в измерении.

    Возвращает:
        Коэффициент масштабирования, равный `target_pxl_count / pxl_count`.
    """
    scale_factor = target_pxl_count / pxl_count  # float
    return scale_factor

def scale_affine3d(
        affine3d: np.ndarray,
        scale_factor: float = 1.0) -> np.ndarray:
    """Корректирует масштаб осей в матрице 3D-аффинных преобразований.

    Аргументы:
        affine3d: Исходная матрица аффинных преобразований.
        scale_factor: Коэффициент масштабирования изображения.

    Возвращает:
        Копию матрицы `affine3d` с пересчитанным масштабом по осям X, Y и Z.
    """
    affine3d_scaled = affine3d.copy()
    affine3d_scaled[0, 0] /= scale_factor
    affine3d_scaled[1, 1] /= scale_factor
    affine3d_scaled[2, 2] /= scale_factor
    return affine3d_scaled

def get_pixel_array_from_pydicom_slice(
    pydicom_slice: pydicom.dataset.FileDataset,
    dtype: type = np.float16) -> np.ndarray:
    """Извлекает пиксели из 2D DICOM-слоя.

    Аргументы:
        pydicom_slice: DICOM-слой, считанный через pydicom.
        dtype: dtype, к которому приводится массив пикселей.

    Возвращает:
        2D-массив пикселей указанного dtype.
    """
    pixel_array =  pydicom_slice.pixel_array.astype(dtype)
    return pixel_array


def dicom_to_nifti(
        input_data_path: str = '',  # путь к исходным файлам DICOM
        output_data_path: str = '',  # куда сохранить файл NIFTI
        origin_output_data_path: str = '',
        filename_prefix: str = '',
        order_for_image: int = 1,
        scale_img3d: bool = True,
        transpose_xy: bool = False,
        save_original_img3d: bool = False,
        n_cpu: int = 1,
        dtype_int: type = np.int16,
        dtype_float: type = np.float16) ->  None:
    """Конвертирует послойный DICOM-снимок челюсти в NIfTI-файл.

    Функция находит подходящие DICOM-слои, сортирует их, собирает 3D-массив,
    переводит значения пикселей в шкалу Хаунсфилда, опционально масштабирует
    изображение и сохраняет результат в формате `.nii.gz`.

    Аргументы:
        input_data_path: Путь к директории с исходными DICOM-файлами.
        output_data_path: Директория для сохранения итогового NIfTI-файла.
        origin_output_data_path: Директория для сохранения изображения в
            исходном разрешении, если `save_original_img3d=True`.
        filename_prefix: Префикс имени создаваемых NIfTI-файлов.
        order_for_image: Порядок интерполяции при масштабировании изображения.
        scale_img3d: Если `True`, масштабировать 3D-изображение до целевого
            размера по оси X.
        transpose_xy: Если `True`, транспонировать оси X и Y после сборки
            3D-массива.
        save_original_img3d: Если `True`, дополнительно сохранить изображение
            в исходном разрешении.
        n_cpu: Количество параллельных потоков для извлечения пикселей.
        dtype_int: Целочисленный dtype для сохранения обработанного изображения.
        dtype_float: Вещественный dtype для промежуточных вычислений.

    Возвращает:
        None. Результат работы сохраняется на диск в виде NIfTI-файла.
    """

    start_time = time()

    # Найти пути к файлам со снимком челюсти.
    f_paths = []
    for dirpath, dirnames, filenames in os.walk(input_data_path):
        target_paths = [os.path.join(dirpath, f)
                        for f in filenames
                        if (f.endswith('.dcm') and (not f.startswith('.')) and (not '(' in f))]
        f_paths.extend(target_paths)

    msg = f'DICOM files count: {len(f_paths)}'
    print(msg)

    # Послойное чтение DICOM.
    # https://github.com/pydicom/pydicom/blob/master/examples/image_processing/reslice.py
    files = []
    for f_path in sorted(f_paths):
        files.append(pydicom.dcmread(f_path))

    # Удалить слои, если они:
    # 1) из неглавной серии слоёв,
    # 2) нецелевого типа,
    # 3) без SliceLocation.
    slices = []
    msg = 'Try find slices with SeriesDescription & ImageType & SliceLocation.'
    print(msg)
    skipcount = 0
    for f in files[ : ]:
        if hasattr(f, 'SeriesDescription') and hasattr(f, 'ImageType') and hasattr(f, 'SliceLocation'):
            if (f.SeriesDescription == 'Акс из') and \
                (str(f.ImageType) == str(['ORIGINAL', 'PRIMARY', 'AXIAL'])):
                slices.append(f)
            else:
                skipcount += 1
        else:
            skipcount += 1

    # Если нет слоёв, удовлетворяющих этим требованиям, то ослабить требования.
    # Удалить слои, если они:
    # 1) нецелевого типа,
    # 2) без SliceLocation.
    if not slices:
        msg = 'Trying find slices with ImageType & SliceLocation.'
        print(msg)
        skipcount = 0
        for f in files[ : ]:
            if hasattr(f, 'ImageType') and hasattr(f, 'SliceLocation'):
                if str(f.ImageType) == str(['ORIGINAL', 'PRIMARY', 'AXIAL']):
                    slices.append(f)
                else:
                    skipcount += 1
            else:
                skipcount += 1

    # Если нет слоёв, удовлетворяющих этим требованиям, то ослабить требования.
    # Удалить слои, если они:
    # 1) нецелевого типа.
    if not slices:
        msg = 'Trying find slices with ImageType.'
        print(msg)
        skipcount = 0
        for f in files[ : ]:
            if hasattr(f, 'ImageType'):
                if str(f.ImageType) == str(['ORIGINAL', 'PRIMARY', 'AXIAL']):
                    slices.append(f)
                else:
                    skipcount += 1
            else:
                skipcount += 1

    # Если нет слоёв, удовлетворяющих этим требованиям, то ослабить требования.
    # Удалить слои, если они:
    # 1) без SliceLocation.
    if not slices:
        msg = 'Trying find slices with SliceLocation.'
        print(msg)
        skipcount = 0
        for f in files[ : ]:
            if hasattr(f, 'SliceLocation'):
                slices.append(f)
            else:
                skipcount += 1

    # Если нет слоёв, удовлетворяющих этим требованиям,
    # то оставить слои из самой длинной серии слоёв.
    if not slices:
        msg = 'Trying find slices by serie size.'
        print(msg)
        # Подсчитать кол-во слоев в каждой серии.
        # Серии идентифицировать по атрибуту 'SeriesInstanceUID'.
        series_size = dict()
        for f in files[ : ]:
            if hasattr(f, 'SeriesInstanceUID'):
                series_size.setdefault(f.SeriesInstanceUID, 0)
                series_size[f.SeriesInstanceUID] += 1
        # Взять слои из самой большой серии.
        if series_size:
            serie_uid = [k for k, v in series_size.items() if v == max(series_size.values())][0]
            skipcount = 0
            for f in files[ : ]:
                if hasattr(f, 'SeriesInstanceUID'):
                    if str(f.SeriesInstanceUID) == str(serie_uid):
                        slices.append(f)
                    else:
                        skipcount += 1
                else:
                    skipcount += 1

    # TODO: реализовать другие варианты ослабления требований, если по-прежнему нет слоёв.

    msg = f'Skipped slices count: {skipcount}'
    print(msg)

    # Убедиться, что слои в правильном порядке.
    if hasattr(slices[0], 'SliceLocation'):
        slices = sorted(slices, key=lambda s: s.SliceLocation)
        msg = 'Slices sorted by SliceLocation.'
        print(msg)

    finish_time = time()
    elapsed_time = finish_time - start_time
    msg = f'Elapsed time: {round(elapsed_time, 1)} seconds.\n'
    print(msg)

    start_time = time()

    # Извлечь пиксели из каждого 2D слоя.
    pixel_arrays_list = joblib.Parallel(
        n_jobs=n_cpu,
        backend='threading',  # 'loky', 'multiprocessing', 'sequential', 'threading'
        verbose=0,
        return_as='list'
    )(joblib.delayed(get_pixel_array_from_pydicom_slice)(s) for s in slices)

    finish_time = time()
    elapsed_time = finish_time - start_time
    msg = f'Pixels extracted.'
    print(msg)

    msg = f'Elapsed time: {round(elapsed_time, 1)} seconds.\n'
    print(msg)

    start_time = time()

    # Создать 3D массив из 2D слоёв.
    img3d = np \
        .stack(pixel_arrays_list, axis=2)\
        .astype(dtype_float)
    if transpose_xy:
        img3d = np.transpose(a=img3d, axes=(1, 0, 2))

    msg = f'Original img3d info: shape = {img3d.shape}, dtype = {img3d.dtype}.'
    print(msg)

    finish_time = time()
    elapsed_time = finish_time - start_time
    msg = f'Elapsed time: {round(elapsed_time, 1)} seconds.\n'
    print(msg)

    start_time = time()

    # Конвертировать значения пикселей в единицы Хаунсфилда (Hounsfield units, HU).
    intercept = dtype_float(slices[0].RescaleIntercept)
    slope = dtype_float(slices[0].RescaleSlope)
    msg = f'Intercept = {intercept}, slope = {slope}'
    print(msg)

    if slope != dtype_float(1.0):
        img3d = slope * img3d
    img3d += intercept

    msg = f'Img3d in Hounsfield scale: shape = {img3d.shape}, dtype = {img3d.dtype}.'
    print(msg)

    finish_time = time()
    elapsed_time = finish_time - start_time
    msg = f'Elapsed time: {round(elapsed_time, 1)} seconds.\n'
    print(msg)

    start_time = time()

    # Global thresholding.
    # Затемнить очень яркие участки (напр., металлические коронки).
    thre_min = dtype_float(0.0)
    thre_max = dtype_float(5000.0)
    # img3d[img3d < thre_min] = thre_min
    # img3d[img3d > thre_max] = thre_max
    # img3d = img3d.astype(dtype_int)
    img3d = np \
        .clip(img3d, thre_min, thre_max) \
        .astype(dtype_int)

    msg = f'Img3d after global thresholding: shape = {img3d.shape}, dtype = {img3d.dtype}.'
    print(msg)

    finish_time = time()
    elapsed_time = finish_time - start_time
    msg = f'Elapsed time: {round(elapsed_time, 1)} seconds.\n'
    print(msg)

    # Сохранить изображение с оригинальным разрешением.
    if save_original_img3d:

        start_time = time()

        # Сохранить 3D np.ndarray в файл формата NII.GZ.
        # Предварительно убедиться, что нужная директория существует:
        # - если её нет, то она будет создана;
        # - если директория уже создана и в ней есть файл с аналогичным именем,
        #   то он будет автоматически перезаписан.
        # Проверка существования директории.
        if not os.path.exists(output_data_path):  # проверяется существование директории, а не файлов в ней!
            os.makedirs(output_data_path, exist_ok=True)
        # Создание матрицы аффинных преобразований
        # (будет тоже сохранена в файле NII.GZ).
        affine3d = (dicom2nifti.common.create_affine(slices))[0]
        # Конвертация изображения из np.ndarray в формат nifti.
        img3d_nifti = nib.Nifti1Image(
            img3d,
            affine=affine3d,
            dtype=dtype_int)
        msg = f'Img3d converted into NIFTI.'
        print(msg)

        finish_time = time()
        elapsed_time = finish_time - start_time
        msg = f'Elapsed time: {round(elapsed_time, 1)} seconds.\n'
        print(msg)

        start_time = time()

        # Сохранение изображения в файл.
        file_name = filename_prefix + 'img3d_original.nii.gz'
        nib.save(img3d_nifti, os.path.join(origin_output_data_path, file_name))

        msg = f'Original img3d saved.'
        print(msg)

        finish_time = time()
        elapsed_time = finish_time - start_time
        msg = f'Elapsed time: {round(elapsed_time, 1)} seconds.\n'
        print(msg)

    # Изменить разрешение изображения по всем трём осям (опционально).
    if scale_img3d:

        start_time = time()

        # Рассчитать коэффициент масштабирования 3D изображения.
        scale_factor = get_scale_factor(img3d.shape[0])  # подгонка масштаба по оси X
        if scale_factor != 1.0:
            # Как изменится разрешение?
            current_shape = img3d.shape
            new_shape = tuple([int(round(scale_factor*i, 0)) for i in current_shape])
            # К исходному изображению добавить
            # один канал (для совместимости с ф-цей ресайзинга).
            img3d_with_channel = np.empty(shape=[1] + list(current_shape))
            img3d_with_channel[0, : , : , : ] = img3d
            # Интерполяция.
            img3d = resample_data_or_seg(
                img3d_with_channel.astype(dtype_int),
                new_shape,
                is_seg=False,  # важный параметр!
                order=order_for_image)[0].astype(dtype_int)  # извлечь новый 3D массив из первого канала

        msg = f'Scaled img3d info: scale factor = {round(scale_factor, 2)}, shape = {img3d.shape}, dtype = {img3d.dtype}.'
        print(msg)

        finish_time = time()
        elapsed_time = finish_time - start_time
        msg = f'Elapsed time: {round(elapsed_time, 1)} seconds.\n'
        print(msg)

    start_time = time()

    # Сохранить 3D np.ndarray в файл формата NII.GZ.
    # Предварительно убедиться, что нужная директория существует:
    # - если её нет, то она будет создана;
    # - если директория уже создана и в ней есть файл с аналогичным именем,
    #   то он будет автоматически перезаписан.
    # Проверка существования директории.
    if not os.path.exists(output_data_path):  # проверяется существование директории, а не файлов в ней!
        os.makedirs(output_data_path, exist_ok=True)
    # Создание матрицы аффинных преобразований
    # (будет тоже сохранена в файле NII.GZ).
    affine3d = (dicom2nifti.common.create_affine(slices))[0]
    if scale_img3d and (scale_factor != 1.0):
        affine3d = scale_affine3d(affine3d, scale_factor)
    # Конвертация изображения из np.ndarray в формат nifti.
    img3d_nifti = nib.Nifti1Image(
        img3d,
        affine=affine3d,
        dtype=dtype_int)
    # Сохранение изображения в файл.
    file_name = filename_prefix + 'img3d_0000.nii.gz'
    nib.save(img3d_nifti, os.path.join(output_data_path, file_name))

    msg = f'Img3d saved.'
    print(msg)

    finish_time = time()
    elapsed_time = finish_time - start_time
    msg = f'Elapsed time: {round(elapsed_time, 1)} seconds.\n'
    print(msg)

    return None


def transpose_xy_in_array3d(
        array3d: np.ndarray,
        dtype: type = np.int16) -> np.ndarray:
    """Транспонирует горизонтальные срезы в 3D-массиве.

    Компенсирует отсутствие транспонирования при чтении DICOM-слоёв в функции
    `dicom_to_nifti`.

    Аргументы:
        array3d: Исходный 3D-массив.
        dtype: dtype, к которому приводится транспонированный массив.

    Возвращает:
        Новый 3D-массив с переставленными осями X и Y.
    """

    array3d_transposed = np \
        .transpose(a=array3d, axes=(1, 0, 2)) \
        .astype(dtype)

    msg = f'XY slices transposed.'
    print(msg)

    return array3d_transposed


def extract_unique_labels_from_seg3d(
        seg3d: np.ndarray,
        background_label: int = 0,
        dtype: type = np.int16) -> list:
    """Извлекает уникальные метки сегментов из 3D-сегментации.

    Аргументы:
        seg3d: 3D-массив сегментационной маски.
        background_label: Метка фона, которую нужно исключить из результата.
        dtype: dtype, к которому приводится `background_label` перед сравнением.

    Возвращает:
        Отсортированный список уникальных меток сегментов без метки фона.
    """

    # Извлечь уникальные метки сегментов.
    unique_labels = sorted(np.unique(seg3d))

    # Метку фона исключить.
    if dtype(background_label) in unique_labels:
        unique_labels.remove(dtype(background_label))

    return unique_labels


def drop_trailing_empty_rows(
    df: pd.DataFrame,
    column_name: str,
    idx_shift: int = 0) -> pd.DataFrame:
    """Удаляет последние строки DataFrame с пустыми значениями в указанном столбце.

    Аргументы:
        df: Исходная таблица.
        column_name: Имя столбца, по которому определяется последняя непустая
            строка.
        idx_shift: Количество строк после последней непустой строки, которые
            нужно оставить в результате.

    Возвращает:
        Копию DataFrame, обрезанную после последней непустой строки с учетом
        `idx_shift`.
    """

    # Перебираем строки с конца до первой непустой ячейки.
    for idx in range(len(df) - 1, -1, -1):
        value = df[column_name].iloc[idx]
        if pd.isna(value):          # пустое значение (None, NaN, NaT)
            continue                # продолжаем подниматься вверх
        else:
            # Обрезаем df, оставляя, при необходимости,
            # несколько пустых ячеек в столбце column_name.
            df = df.iloc[ :idx + idx_shift + 1].copy()
            # Заканчиваем перебор строк.
            break
    return df


def export_or_add_with_formatting(
        df,
        col_pairs,
        file_path,
        sheet_name: str = 'Sheet1',
        condition_value = 1,
        light_green_color: str = '#90EE90',
        dark_green_color: str = '#006400') -> None:
    """Экспортирует DataFrame в Excel с форматированием связанных столбцов.

    Поддерживает создание нового `.xlsx` файла или добавление нового листа в
    существующий файл. После записи закрывает workbook и запускает сборку мусора,
    чтобы файл корректно освобождался в Windows. Созданный XLSX-файл корректно
    открывается в MS Excel 2010.

    Аргументы:
        df: Исходная экспортируемая таблица.
        col_pairs: Список пар `(col_format, col_condition)`, где `col_format` —
            столбец для форматирования, а `col_condition` — столбец с условием.
        file_path: Путь к выходному `.xlsx` файлу.
        sheet_name: Название листа в выходном файле.
        condition_value: Значение в столбце-условии, при котором применяется
            заливка.
        light_green_color: HEX-цвет для ячеек форматируемых столбцов.
        dark_green_color: HEX-цвет для ячеек столбцов-условий.

    Возвращает:
        None. Функция создает или обновляет Excel-файл на диске.

    Исключения:
        ValueError: Если один из указанных столбцов отсутствует в `df` или лист
            `sheet_name` уже существует в файле.
    """

    # Проверка столбцов
    all_cols = set(df.columns)
    for fmt_col, cond_col in col_pairs:
        if fmt_col not in all_cols:
            raise ValueError(f"Столбец '{fmt_col}' не найден")
        if cond_col not in all_cols:
            raise ValueError(f"Столбец '{cond_col}' не найден")

    light_fill = PatternFill(
        start_color=light_green_color.lstrip('#'),
        end_color=light_green_color.lstrip('#'),
        fill_type='solid')
    dark_fill = PatternFill(
        start_color=dark_green_color.lstrip('#'),
        end_color=dark_green_color.lstrip('#'),
        fill_type='solid')

    def apply_formatting(worksheet, data_df):
        """Применяет заливку к ячейкам листа по заданным парам столбцов.

        Аргументы:
            worksheet: Лист openpyxl, к которому применяется форматирование.
            data_df: DataFrame с данными, записанными на лист.

        Возвращает:
            None. Форматирование применяется напрямую к объекту `worksheet`.
        """
        col_index = {name: i+1 for i, name in enumerate(data_df.columns)}
        for row_idx, (_, row) in enumerate(data_df.iterrows(), start=2):
            for fmt_col, cond_col in col_pairs:
                if row[cond_col] == condition_value:
                    worksheet.cell(row=row_idx, column=col_index[fmt_col]).fill = light_fill
                    worksheet.cell(row=row_idx, column=col_index[cond_col]).fill = dark_fill

    # ---- Создание нового файла ----
    if not os.path.exists(file_path):
        wb = Workbook()
        # Удаляем стандартный лист
        if wb.sheetnames:
            default_sheet = wb.active
            wb.remove(default_sheet)
        ws = wb.create_sheet(title=sheet_name)

        # Заголовки и данные
        for col_idx, col_name in enumerate(df.columns, start=1):
            ws.cell(row=1, column=col_idx, value=col_name)
        for row_idx, row_values in enumerate(df.values, start=2):
            for col_idx, value in enumerate(row_values, start=1):
                ws.cell(row=row_idx, column=col_idx, value=value)

        apply_formatting(ws, df)
        wb.save(file_path)
        wb.close()
        # Принудительно удаляем объект и собираем мусор
        del wb
        gc.collect()
        print(f"New file created: '{file_path}'")
        return

    # ---- Добавление листа в существующий файл ----
    wb = load_workbook(file_path)
    try:
        if sheet_name in wb.sheetnames:
            raise ValueError(f"!!! Sheet '{sheet_name}' already exists !!!")
        ws = wb.create_sheet(title=sheet_name)

        # Заголовки
        for col_idx, col_name in enumerate(df.columns, start=1):
            ws.cell(row=1, column=col_idx, value=col_name)
        # Данные
        for row_idx, row_values in enumerate(df.values, start=2):
            for col_idx, value in enumerate(row_values, start=1):
                ws.cell(row=row_idx, column=col_idx, value=value)

        apply_formatting(ws, df)
        wb.save(file_path)
    finally:
        wb.close()
        del wb
        gc.collect()

    print(f"Sheet '{sheet_name}' added to '{file_path}'")