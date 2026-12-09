"""Модуль для расчёта пересечений сегментов 1-го и 2-го этапов разметки.

Для каждой пары «сегмент 1-го этапа × сегмент 2-го этапа» считается доля
объёма сегмента 1-го этапа, попавшая внутрь сегмента 2-го этапа:

    100 * |A ∩ B| / |A|

Затем к статистике подклеиваются ответы врачей и формируются Excel-отчёты
с отдельным листом на каждого разметчика и условным форматированием.

Запуск:
    python 2_calc_intersections.py
    python 2_calc_intersections.py --markers Анастасия Егор
    python 2_calc_intersections.py --no-answers
"""

import argparse
import os
import sys
from datetime import datetime
from time import time

import nibabel as nib
import numpy as np
import pandas as pd

# Импорт из локальных скриптов.
# Импортируем явно: раньше здесь стояло `from functions import *`,
# и, например, nibabel был доступен скрипту только как побочный эффект
# этого импорта — любое переименование в functions.py ломало расчёт молча.
from constants import (
    ANSWERS_DIRPATH,
    FALLBACK_MARKER_ID,
    IMG_REGISTRY_FILEPATH,
    IMG_REGISTRY_SHEET_NAME,
    MAPPING_FILEPATH,
    MAPPING_SHEET_NAME,
    REPORTS_DIRPATH,
    SEG3D_FILENAME,
    SEG3D_PARENT_DIRPATH,
    SEG3D_TEETH_DIRPATH,
    TEETH_AVERAGED_DIRNAME,
    TEETH_PER_MARKER_DIRNAME,
    validate_config,
)
from functions import (
    create_labels_dict,
    drop_trailing_empty_rows,
    export_or_add_with_formatting,
    normalize_text,
)

##############################
# Параметры расчёта          #
##############################

# Сегменты 2-го этапа, которые попадают в итоговую таблицу.
STAGE2_SEG_NAMES = ('implant', 'koronka', 'shtift')

# Зубы, для которых в таблице ответов есть столбцы-условия.
ANSWER_TOOTH_NUMBERS = [
    f'{i}{j}' for i in range(1, 5) for j in range(1, 8)]

# Значение в столбце-условии, при котором ячейка подсвечивается.
ANSWER_CONDITION_VALUE = 'да'

# Директории с такими префиксами не обрабатываются.
SKIP_DIRNAME_PREFIXES = ('_', '.', 'archive')

DTYPE = np.int16


def _is_skipped(dirname: str) -> bool:
    """Проверяет, нужно ли пропустить директорию."""
    return any(dirname.startswith(p) for p in SKIP_DIRNAME_PREFIXES)


def _list_dirs(dirpath: str) -> list:
    """Возвращает отсортированный список поддиректорий без служебных."""
    if not os.path.isdir(dirpath):
        return list()
    return sorted(
        d for d in os.listdir(dirpath)
        if os.path.isdir(os.path.join(dirpath, d)) and not _is_skipped(d))


##############################
# Сопоставление этапов       #
##############################

def build_stage1_dirpaths(seg3d_teeth_dirpath: str) -> dict:
    """Собирает пути к разметкам зубов 1-го этапа.

    Раньше этот словарь был захардкожен тремя именами разметчиков, из-за чего
    разметки четвёртого просто не находились — и никакой ошибки при этом
    не возникало.

    Аргументы:
        seg3d_teeth_dirpath: Корень с обработанными масками зубов.

    Возвращает:
        Словарь `'avg' -> путь к усреднённым разметкам` плюс по ключу
        на каждого разметчика из `part_2`.
    """
    dirpaths = dict()

    averaged_dirpath = os.path.join(seg3d_teeth_dirpath, TEETH_AVERAGED_DIRNAME)
    if os.path.isdir(averaged_dirpath):
        dirpaths['avg'] = averaged_dirpath
    else:
        print(f"!!! Нет директории с усреднёнными разметками: '{averaged_dirpath}' !!!")

    per_marker_dirpath = os.path.join(seg3d_teeth_dirpath, TEETH_PER_MARKER_DIRNAME)
    for marker_id in _list_dirs(per_marker_dirpath):
        dirpaths[marker_id] = os.path.join(per_marker_dirpath, marker_id)

    return dirpaths


def _search_order(marker_id: str, available_markers: list) -> list:
    """Определяет порядок поиска разметки 1-го этапа у разметчиков.

    Предпочтение: сначала свои разметки, затем разметки основного
    разметчика (`FALLBACK_MARKER_ID`), затем остальные по алфавиту.

    Аргументы:
        marker_id: Разметчик, для которого ищется пара.
        available_markers: Разметчики, у которых есть разметки зубов.

    Возвращает:
        Список идентификаторов разметчиков в порядке поиска.
    """
    rest = sorted(i for i in available_markers if i != marker_id)
    if FALLBACK_MARKER_ID in rest:
        rest.remove(FALLBACK_MARKER_ID)
        rest.insert(0, FALLBACK_MARKER_ID)

    if marker_id in available_markers:
        return [marker_id, *rest]
    return rest


def map_stage1_to_stage2(
        marker_id: str,
        seg3d_dirpath_2: str,
        stage1_dirpaths: dict) -> tuple:
    """Сопоставляет разметки 2-го этапа с разметками зубов 1-го этапа.

    Аргументы:
        marker_id: Идентификатор разметчика.
        seg3d_dirpath_2: Директория с масками 2-го этапа этого разметчика.
        stage1_dirpaths: Результат `build_stage1_dirpaths()`.

    Возвращает:
        Кортеж `(dirpaths_mapping, missing_rows)`, где `dirpaths_mapping` —
        словарь `путь к разметке 1-го этапа -> путь к разметке 2-го этапа`.
    """
    dirpaths_mapping = dict()
    missing_rows = list()

    patient_ids_2 = [
        i for i in os.listdir(seg3d_dirpath_2)
        # Не брать проблемные разметки (напр., с несовпадающим размером).
        if not i.startswith('_')]
    print(f'Patients count: {len(patient_ids_2)}')

    per_marker_ids = [k for k in stage1_dirpaths if k != 'avg']

    for patient_id_2 in patient_ids_2:
        dirpath_2 = os.path.join(seg3d_dirpath_2, patient_id_2)
        patient_key = normalize_text(patient_id_2)
        dirpath_1 = ''

        # Сначала искать среди усреднённых разметок (1-я пачка данных).
        if 'avg' in stage1_dirpaths:
            matched = [
                d for d in os.listdir(stage1_dirpaths['avg'])
                if normalize_text(d) == patient_key]
            if matched:
                dirpath_1 = os.path.join(stage1_dirpaths['avg'], matched[0])
                dirpaths_mapping[dirpath_1] = dirpath_2
                continue

        # Затем среди неусреднённых разметок (2-я пачка данных).
        for source_marker_id in _search_order(marker_id, per_marker_ids):
            source_dirpath = stage1_dirpaths[source_marker_id]
            matched = [
                d for d in os.listdir(source_dirpath)
                if normalize_text(d) == patient_key]
            if matched:
                dirpath_1 = os.path.join(source_dirpath, matched[0])
                dirpaths_mapping[dirpath_1] = dirpath_2
                if source_marker_id != marker_id:
                    print(f'Dirpath for {marker_id} & {patient_id_2} was found from {source_marker_id}')
                break

        if not dirpath_1:
            missing_rows.append({
                'marker_id': marker_id,
                'patient_id': patient_id_2})
            print(f'!!! {marker_id} & {patient_id_2}: no seg3d for the 1st stage !!!')

    print(f'Patients mapped count: {len(dirpaths_mapping)}')
    return dirpaths_mapping, missing_rows


##############################
# Расчёт пересечений         #
##############################

def confusion_counts(
        seg3d_1: np.ndarray,
        seg3d_2: np.ndarray,
        n_labels: int) -> np.ndarray:
    """Строит матрицу сопряжённости меток двух масок за один проход.

    `confusion[i, j]` — число вокселей, где в маске 1-го этапа стоит метка `i`,
    а в маске 2-го этапа — метка `j`. Суммы по строке дают объём сегмента
    1-го этапа, по столбцу — объём сегмента 2-го этапа.

    Раньше вместо этого был двойной цикл по меткам, и на каждую пару
    создавались три булевых массива на весь объём: для 32 зубов и 3 сегментов
    2-го этапа — почти три сотни полноразмерных временных массивов.
    Здесь берутся только воксели объединения разметок.

    Аргументы:
        seg3d_1: Маска 1-го этапа.
        seg3d_2: Маска 2-го этапа той же формы.
        n_labels: Верхняя граница значений меток (максимальная метка + 1).

    Возвращает:
        Матрицу формы `(n_labels, n_labels)` с числом вокселей.
    """
    selection = (seg3d_1 != 0) | (seg3d_2 != 0)
    values_1 = seg3d_1[selection].astype(np.int64)
    values_2 = seg3d_2[selection].astype(np.int64)

    return np.bincount(
        values_1 * n_labels + values_2,
        minlength=n_labels * n_labels).reshape(n_labels, n_labels)


def calc_intersections_for_pair(
        dirpath_1: str,
        dirpath_2: str,
        marker_id: str,
        label_to_name: dict,
        n_labels: int) -> tuple:
    """Считает проценты пересечений для одной пары разметок.

    Аргументы:
        dirpath_1: Директория с маской 1-го этапа.
        dirpath_2: Директория с маской 2-го этапа.
        marker_id: Идентификатор разметчика.
        label_to_name: Словарь `метка -> имя сегмента`.
        n_labels: Верхняя граница значений меток.

    Возвращает:
        Кортеж `(intersection_rows, inequal_shape_row)`. Второй элемент —
        None, если размеры массивов совпали.
    """
    patient_id = os.path.basename(dirpath_2)

    path_to_nifti_1 = os.path.join(dirpath_1, SEG3D_FILENAME)
    path_to_nifti_2 = os.path.join(dirpath_2, SEG3D_FILENAME)

    seg3d_1 = np.asarray(nib.load(path_to_nifti_1).dataobj).astype(DTYPE)
    seg3d_2 = np.asarray(nib.load(path_to_nifti_2).dataobj).astype(DTYPE)

    if seg3d_1.shape != seg3d_2.shape:
        print('!!! Mask shapes are different !!!')
        return list(), {
            'marker_id': marker_id,
            'patient_id': patient_id,
            'shape_1': str(seg3d_1.shape),
            'shape_2': str(seg3d_2.shape),
            'filepath_1': path_to_nifti_1,
            'filepath_2': path_to_nifti_2}

    confusion = confusion_counts(seg3d_1, seg3d_2, n_labels)
    counts_1 = confusion.sum(axis=1)  # объёмы сегментов 1-го этапа
    counts_2 = confusion.sum(axis=0)  # объёмы сегментов 2-го этапа

    labels_1 = [i for i in range(1, n_labels) if counts_1[i] > 0]
    labels_2 = [j for j in range(1, n_labels) if counts_2[j] > 0]

    rows = list()
    for label_1 in labels_1:
        volume_1 = int(counts_1[label_1])
        for label_2 in labels_2:
            rows.append({
                'marker_id': marker_id,
                'patient_id': patient_id,
                'seg_name_1': label_to_name[label_1],
                'seg_name_2': label_to_name[label_2],
                'intersection_%': 100.0 * int(confusion[label_1, label_2]) / volume_1})

    return rows, None


def calc_intersections(
        marker_ids: list,
        seg3d_parent_dirpath: str,
        stage1_dirpaths: dict,
        label_to_name: dict,
        n_labels: int) -> tuple:
    """Считает пересечения по всем разметчикам.

    Аргументы:
        marker_ids: Идентификаторы разметчиков.
        seg3d_parent_dirpath: Корень с масками 2-го этапа.
        stage1_dirpaths: Результат `build_stage1_dirpaths()`.
        label_to_name: Словарь `метка -> имя сегмента`.
        n_labels: Верхняя граница значений меток.

    Возвращает:
        Кортеж `(intersection_rows, missing_rows, inequal_shape_rows)`.
    """
    intersection_rows = list()
    missing_rows = list()
    inequal_shape_rows = list()

    for marker_id in marker_ids:
        print(marker_id)

        seg3d_dirpath_2 = os.path.join(seg3d_parent_dirpath, marker_id)
        dirpaths_mapping, marker_missing = map_stage1_to_stage2(
            marker_id=marker_id,
            seg3d_dirpath_2=seg3d_dirpath_2,
            stage1_dirpaths=stage1_dirpaths)
        missing_rows.extend(marker_missing)

        iter_total_count = len(dirpaths_mapping)
        for counter, (dirpath_1, dirpath_2) in enumerate(dirpaths_mapping.items(), start=1):
            start_time = time()
            print(f'##### {counter}/{iter_total_count} {os.path.basename(dirpath_2)} #####')

            # Одна битая пара не должна обрывать многочасовой прогон.
            try:
                rows, inequal_row = calc_intersections_for_pair(
                    dirpath_1=dirpath_1,
                    dirpath_2=dirpath_2,
                    marker_id=marker_id,
                    label_to_name=label_to_name,
                    n_labels=n_labels)
            except Exception as error:  # noqa: BLE001
                print(f'!!! Failed: {error} !!!')
                inequal_shape_rows.append({
                    'marker_id': marker_id,
                    'patient_id': os.path.basename(dirpath_2),
                    'shape_1': '',
                    'shape_2': '',
                    'filepath_1': os.path.join(dirpath_1, SEG3D_FILENAME),
                    'filepath_2': os.path.join(dirpath_2, SEG3D_FILENAME),
                    'error': str(error)})
                continue

            intersection_rows.extend(rows)
            if inequal_row is not None:
                inequal_shape_rows.append(inequal_row)

            print(f'Elapsed time: {round((time() - start_time) / 60.0, 2)} minute(s).')

        print()

    return intersection_rows, missing_rows, inequal_shape_rows


##############################
# Ответы врачей              #
##############################

def load_patient_fio_to_id(registry_filepath: str) -> pd.DataFrame:
    """Загружает соответствие ФИО пациента и идентификатора снимка.

    Аргументы:
        registry_filepath: Путь к Excel-реестру снимков.

    Возвращает:
        DataFrame со столбцами `FIO` и `patient_id`, оба нормализованы.
    """
    registry_df = pd \
        .read_excel(registry_filepath, sheet_name=IMG_REGISTRY_SHEET_NAME) \
        .drop_duplicates(ignore_index=True) \
        .sort_values(by='Исходный', ignore_index=True)

    fio_column = 'Преобразованный (как в ответах врача)'
    registry_df = registry_df \
        .loc[~registry_df[fio_column].isna()] \
        .reset_index(drop=True)

    fio_to_id_df = registry_df[[fio_column, 'Исходный']] \
        .copy() \
        .dropna(ignore_index=True) \
        .rename({fio_column: 'FIO', 'Исходный': 'patient_id'}, axis=1)

    fio_to_id_df['FIO'] = fio_to_id_df['FIO'].apply(normalize_text)
    fio_to_id_df['patient_id'] = fio_to_id_df['patient_id'].apply(normalize_text)
    fio_to_id_df.drop_duplicates(ignore_index=True, inplace=True)

    return fio_to_id_df


def _read_one_answers_file(filepath: str) -> pd.DataFrame:
    """Читает и нормализует одну таблицу ответов врачей."""
    # Лист называется по-разному в разных выгрузках: пробуем 'Лист1',
    # иначе берём первый лист файла.
    try:
        answers_df = pd.read_excel(filepath, sheet_name='Лист1', index_col=None)
    except ValueError:
        answers_df = pd.read_excel(filepath, sheet_name=0, index_col=None)

    # Первые два столбца — ФИО и русское имя сегмента, остальные — зубы.
    answers_df.columns = ['FIO', 'seg_name_ru', *list(answers_df.columns)[2:]]
    answers_df.columns = [str(i) for i in answers_df.columns]

    # Удалить хвостовые строки без ИД пациента (кроме первых трёх).
    answers_df = drop_trailing_empty_rows(
        df=answers_df, column_name='FIO', idx_shift=3)

    answers_df['FIO'] = answers_df['FIO'].ffill()
    answers_df['seg_name_ru'] = answers_df['seg_name_ru'].fillna('_')
    answers_df = answers_df.astype(object).fillna('')
    answers_df['FIO'] = answers_df['FIO'].apply(normalize_text)

    # Нормализовать сами ответы.
    for i in range(2, answers_df.shape[1]):
        answers_df.iloc[:, i] = answers_df.iloc[:, i].astype(str).str.lower()

    return answers_df


def load_answers(answers_dirpath: str, filenames: list | None = None) -> pd.DataFrame:
    """Загружает ответы врачей из всех таблиц в директории.

    Раньше имя файла было зашито в код (`Проверка_разметки_врачами_2_этап.xlsx`),
    хотя в директории лежат другие файлы — скрипт падал с FileNotFoundError
    уже после всех расчётов пересечений.

    Аргументы:
        answers_dirpath: Директория с таблицами ответов.
        filenames: Явный список файлов. Если не задан, читаются все `.xlsx`.

    Возвращает:
        Объединённый DataFrame с ответами врачей.

    Исключения:
        FileNotFoundError: Если читать нечего.
    """
    if filenames:
        candidates = list(filenames)
    else:
        candidates = sorted(
            f for f in os.listdir(answers_dirpath)
            # ~$ — временные файлы, которые Excel создаёт рядом с открытыми.
            if f.lower().endswith('.xlsx') and not f.startswith('~$'))

    if not candidates:
        raise FileNotFoundError(
            f"В '{answers_dirpath}' нет ни одной таблицы .xlsx с ответами врачей.")

    frames = list()
    for filename in candidates:
        filepath = os.path.join(answers_dirpath, filename)
        try:
            frame = _read_one_answers_file(filepath)
        except Exception as error:  # noqa: BLE001
            print(f"!!! Не удалось прочитать '{filename}': {error} !!!")
            continue
        print(f"Answers loaded: '{filename}' — {frame.shape[0]} rows, {frame.shape[1]} columns")
        frames.append(frame)

    if not frames:
        raise FileNotFoundError(
            f"Ни одну таблицу ответов в '{answers_dirpath}' прочитать не удалось.")

    answers_df = pd.concat(frames, ignore_index=True, sort=False)
    answers_df = answers_df.astype(object).fillna('')
    answers_df.drop_duplicates(ignore_index=True, inplace=True)

    return answers_df


def build_marker_sheet(
        intersection_stats_df: pd.DataFrame,
        marker_id: str,
        patient_fio_to_id_df: pd.DataFrame,
        segname_en_to_ru_df: pd.DataFrame,
        answers_df: pd.DataFrame) -> pd.DataFrame:
    """Строит итоговую таблицу по одному разметчику в стиле ответов врачей.

    Аргументы:
        intersection_stats_df: Статистика пересечений по всем разметчикам.
        marker_id: Идентификатор разметчика.
        patient_fio_to_id_df: Соответствие ФИО и ИД пациента.
        segname_en_to_ru_df: Соответствие английских и русских имён сегментов.
        answers_df: Ответы врачей.

    Возвращает:
        Готовую к выгрузке таблицу.
    """
    stats_df = intersection_stats_df \
        .loc[intersection_stats_df['marker_id'] == marker_id] \
        .reset_index(drop=True)

    pivot_df = pd \
        .pivot_table(
            data=stats_df,
            index=['patient_id', 'seg_name_2'],
            columns='seg_name_1',
            values='intersection_%',
            aggfunc='sum',
            dropna=True,
            fill_value=np.nan,
            sort=True) \
        .reset_index()
    pivot_df.columns.name = None
    print(f'rows after pivot: {pivot_df.shape[0]}')

    # Добавить ФИО пациентов. Строк может стать больше,
    # если одному ИД соответствует несколько ФИО в ответах врачей.
    pivot_df = pivot_df.merge(patient_fio_to_id_df, on='patient_id', how='left')
    print(f'rows after FIO merge: {pivot_df.shape[0]}')

    # Добавить русские названия сегментов.
    pivot_df.rename({'seg_name_2': 'seg_name_en'}, axis=1, inplace=True)
    pivot_df = pivot_df.merge(segname_en_to_ru_df, on='seg_name_en', how='left')

    # Запомнить, для каких пациентов есть разметка.
    unique_patient_ids = sorted(pivot_df['patient_id'].unique())
    unique_fios = sorted(pivot_df['FIO'].astype(str).unique())

    # Добавить правильные ответы: outer, чтобы появились строки
    # для каждого сегмента, даже не размеченного.
    pivot_df = pivot_df.merge(
        answers_df, on=['FIO', 'seg_name_ru'], how='outer', sort=True)
    print(f'rows after answers merge: {pivot_df.shape[0]}')

    # Оставить только пациентов, для которых была сделана разметка.
    pivot_df = pivot_df \
        .loc[(pivot_df['patient_id'].isin(unique_patient_ids) |
              pivot_df['FIO'].isin(unique_fios)) &
             (pivot_df['seg_name_ru'] != '_')] \
        .drop('seg_name_en', axis=1) \
        .reset_index(drop=True)

    # Заполнить пропуски в столбце с patient_id.
    pivot_df = pivot_df.merge(
        patient_fio_to_id_df, on='FIO', how='left', suffixes=['_1', '_2'])
    pivot_df['patient_id'] = pivot_df['patient_id_1'].copy()
    pivot_df.loc[pivot_df['patient_id_1'].isna(), 'patient_id'] = \
        pivot_df.loc[pivot_df['patient_id_1'].isna(), 'patient_id_2']
    pivot_df.drop(['patient_id_1', 'patient_id_2'], axis=1, inplace=True)

    # Переупорядочить столбцы и строки.
    first_columns = ['patient_id', 'FIO', 'seg_name_ru']
    pivot_df = pivot_df[
        [*first_columns, *[i for i in pivot_df.columns if i not in first_columns]]]
    pivot_df.sort_values(by=['FIO', 'seg_name_ru'], ignore_index=True, inplace=True)

    # После слияний могли появиться дубликаты строк.
    pivot_df.drop_duplicates(ignore_index=True, inplace=True)
    print(f'rows final: {pivot_df.shape[0]}')

    # Диагностика: на каждого пациента должно приходиться по 3 сегмента.
    fio_count = pivot_df['FIO'].value_counts().reset_index()
    unexpected_fio = fio_count[fio_count['count'] != 3]
    if not unexpected_fio.empty:
        print(f'\nFIO != 3:\n{unexpected_fio}')

    patient_id_count = pivot_df['patient_id'].value_counts().reset_index()
    unexpected_patient = patient_id_count[patient_id_count['count'] != 3]
    if not unexpected_patient.empty:
        print(f'\npatient_id != 3:\n{unexpected_patient}')

    return pivot_df


##############################
# Точка входа                #
##############################

def parse_args(argv=None) -> argparse.Namespace:
    """Разбирает аргументы командной строки."""
    parser = argparse.ArgumentParser(
        description='Расчёт пересечений сегментов 1-го и 2-го этапов разметки.')
    parser.add_argument(
        '--seg3d', default=SEG3D_PARENT_DIRPATH,
        help='Директория с масками 2-го этапа: <разметчик>/<пациент>/.')
    parser.add_argument(
        '--teeth', default=SEG3D_TEETH_DIRPATH,
        help='Директория с масками зубов 1-го этапа.')
    parser.add_argument(
        '--reports', default=REPORTS_DIRPATH,
        help='Директория для отчётов.')
    parser.add_argument(
        '--answers', default=ANSWERS_DIRPATH,
        help='Директория с таблицами ответов врачей.')
    parser.add_argument(
        '--registry', default=IMG_REGISTRY_FILEPATH,
        help='Excel-реестр снимков.')
    parser.add_argument(
        '--mapping', default=MAPPING_FILEPATH,
        help='Excel-файл с маппингом английских и русских имён сегментов.')
    parser.add_argument(
        '--answers-file', nargs='*', default=None,
        help='Явные имена файлов ответов внутри --answers. По умолчанию читаются все .xlsx.')
    parser.add_argument(
        '--markers', nargs='*', default=None,
        help='Разметчики для обработки. По умолчанию — все из --seg3d.')
    parser.add_argument(
        '--no-answers', action='store_true',
        help='Посчитать только пересечения, без ответов врачей.')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    """Считает пересечения и формирует Excel-отчёты."""
    args = parse_args(argv)

    # Проверить конфигурацию до расчётов, а не после них: раньше скрипт
    # доходил до чтения таблицы ответов уже после всех пересечений.
    validate_config(
        '2_calc_intersections_no_answers' if args.no_answers
        else '2_calc_intersections')

    global_start_time = time()
    current_datetime = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')

    labels = create_labels_dict()
    label_to_name = {int(v): k for k, v in labels.items() if k != 'background'}
    n_labels = max(label_to_name) + 1

    os.makedirs(args.reports, exist_ok=True)

    ######################
    # Анализ пересечений #
    ######################

    stage1_dirpaths = build_stage1_dirpaths(args.teeth)
    print(f'Stage 1 sources: {sorted(stage1_dirpaths)}')

    # Список разметчиков берём из файловой системы, а не из захардкоженного
    # списка: раньше новый разметчик просто выпадал из расчёта.
    marker_ids = args.markers or _list_dirs(args.seg3d)
    if not marker_ids:
        print(f"!!! В '{args.seg3d}' нет ни одной директории разметчика !!!")
        return 1
    print(f'Markers: {marker_ids}')

    intersection_rows, missing_rows, inequal_shape_rows = calc_intersections(
        marker_ids=marker_ids,
        seg3d_parent_dirpath=args.seg3d,
        stage1_dirpaths=stage1_dirpaths,
        label_to_name=label_to_name,
        n_labels=n_labels)

    intersection_stats_df = pd.DataFrame(intersection_rows)
    missing_seg3d_stats_df = pd.DataFrame(missing_rows)
    inequal_shape_stats_df = pd.DataFrame(inequal_shape_rows)

    if intersection_stats_df.empty:
        print('!!! Не посчитано ни одного пересечения !!!')
        return 1

    # Сохранить сырую статистику. Отдельными листами — пациенты без разметки
    # 1-го этапа и пациенты с несовпадающими размерами массивов: для них
    # анализ пересечений придётся делать вручную (напр., в 3D Slicer).
    stats_filepath = os.path.join(
        args.reports, f'cross_stage_intersection_stats_{current_datetime}.xlsx')
    with pd.ExcelWriter(stats_filepath, engine='openpyxl') as writer:
        intersection_stats_df.to_excel(writer, sheet_name='intersections', index=False)
        missing_seg3d_stats_df.to_excel(writer, sheet_name='missing_seg3d_1', index=False)
        inequal_shape_stats_df.to_excel(writer, sheet_name='inequal_shapes', index=False)
    print(f"Stats saved to: '{stats_filepath}'")

    if args.no_answers:
        print(f'Done within {round((time() - global_start_time) / 60.0, 2)} minute(s).')
        return 0

    #############################
    # Добавление ответов врачей #
    #############################

    patient_fio_to_id_df = load_patient_fio_to_id(args.registry)
    segname_en_to_ru_df = pd.read_excel(args.mapping, sheet_name=MAPPING_SHEET_NAME)
    answers_df = load_answers(args.answers, args.answers_file)

    intersection_stats_df['patient_id'] = intersection_stats_df['patient_id'].apply(normalize_text)

    print('Patients per marker:')
    print(intersection_stats_df.groupby('marker_id')['patient_id'].nunique().reset_index())

    # Удалить строки для нерелевантных сегментов 2-го этапа (зубы, заболевания).
    rows_before = intersection_stats_df.shape[0]
    intersection_stats_df = intersection_stats_df \
        .loc[intersection_stats_df['seg_name_2'].isin(STAGE2_SEG_NAMES)] \
        .reset_index(drop=True)
    print(f'rows: {rows_before} -> {intersection_stats_df.shape[0]}')

    if intersection_stats_df.empty:
        print('!!! После фильтрации по сегментам 2-го этапа не осталось строк !!!')
        return 1

    intersection_stats_df.sort_values(
        by=['marker_id', 'patient_id', 'seg_name_1', 'seg_name_2'],
        ignore_index=True,
        inplace=True)

    # Пары столбцов для условного форматирования:
    # (столбец с процентом пересечения, столбец-условие с ответом врача).
    output_filepath = stats_filepath.replace('.xlsx', '_with_answers.xlsx')
    if os.path.exists(output_filepath):
        os.remove(output_filepath)
        print(f"File '{output_filepath}' deleted.")

    for marker_id in sorted(intersection_stats_df['marker_id'].unique()):
        print(f'##### {marker_id} #####')

        pivot_df = build_marker_sheet(
            intersection_stats_df=intersection_stats_df,
            marker_id=marker_id,
            patient_fio_to_id_df=patient_fio_to_id_df,
            segname_en_to_ru_df=segname_en_to_ru_df,
            answers_df=answers_df)

        col_pairs = [
            (f'tooth_{tooth}', tooth)
            for tooth in ANSWER_TOOTH_NUMBERS
            if (f'tooth_{tooth}' in pivot_df.columns) and (tooth in pivot_df.columns)]

        export_or_add_with_formatting(
            df=pivot_df.round(5),
            col_pairs=col_pairs,
            file_path=output_filepath,
            sheet_name=marker_id,
            condition_value=ANSWER_CONDITION_VALUE)

        print()

    # Пояснение: если в строке все пересечения равны NaN, то у этого пациента
    # этот сегмент не был размечен, т.е. полностью отсутствует на 2-м этапе.

    print(f'Intersection stats calculated within '
          f'{round((time() - global_start_time) / 60.0, 2)} minute(s).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
