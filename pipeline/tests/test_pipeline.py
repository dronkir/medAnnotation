"""Тесты пайплайна обработки разметки.

Файл живёт в `pipeline/tests/`. Запуск из корня репозитория:
    pytest

Директория `pipeline/` намеренно не является пакетом (в ней нет `__init__.py`),
поэтому `python manage.py test` эти тесты не подхватывает — у Django свои,
в приложениях.

Модули пайплайна называются с цифры в начале (`2_calc_intersections.py`),
поэтому обычный `import` для них не работает — грузим через importlib.
"""

import importlib.util
import sys
import unicodedata
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

# Корень пайплайна — родительская директория для tests/.
PIPELINE_ROOT = Path(__file__).resolve().parent.parent

# Нужно, чтобы внутри модулей пайплайна работали
# `from constants import ...` и `from functions import ...`.
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))


def _load(module_filename: str, module_name: str):
    """Загружает модуль пайплайна по имени файла."""
    spec = importlib.util.spec_from_file_location(
        module_name, PIPELINE_ROOT / module_filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


calc = _load('2_calc_intersections.py', 'calc_intersections_module')
analyze = _load('3_analyze_annotations.py', 'analyze_annotations_module')

from constants import (  # noqa: E402
    SEG_COLOR_TO_ORIGINAL_SEG_NAME,
    SEG_COLOR_TO_SEG_NAME,
)
from functions import (  # noqa: E402
    create_labels_dict,
    drop_trailing_empty_rows,
    normalize_text,
)

##############################
# normalize_text             #
##############################

@pytest.mark.parametrize('raw, expected', [
    ('  Иванов Иван  ', 'иванов_иван'),
    ('Петров-Водкин', 'петров_водкин'),
    ('А.Б.Смирнов', 'а_б_смирнов'),
    ('Noname   Noname', 'noname_noname'),
    ('О\'Коннор', 'о_коннор'),
    ('«Кавычки»', '_кавычки_'),
])
def test_normalize_text_basic(raw, expected):
    assert normalize_text(raw) == expected


def test_normalize_text_strips_google_drive_timestamp():
    """Метка выгрузки Google Drive и всё после неё должны отбрасываться."""
    raw = 'adamjan_el_mira_al_bertovna_1971_08_05-20250621T145728Z-1-001'
    assert normalize_text(raw) == 'adamjan_el_mira_al_bertovna_1971_08_05'


def test_normalize_text_normalizes_unicode():
    """'й' из двух кодовых точек должна совпадать с предкомбинированной."""
    decomposed = 'Николай'   # 'Николай' с комбинирующим знаком
    precomposed = 'Николай'
    assert decomposed != precomposed          # действительно разные строки
    assert unicodedata.normalize('NFC', decomposed) == precomposed
    assert normalize_text(decomposed) == normalize_text(precomposed)


def test_normalize_text_matches_across_sources():
    """Один пациент из разных источников должен сводиться к одному ключу."""
    from_drive = '20240522_Бобрецов_Николай_Владимирович_1977_09_20'
    from_answers = '20240522 Бобрецов Николай Владимирович 1977.09.20'
    assert normalize_text(from_drive) == normalize_text(from_answers)


##############################
# create_labels_dict         #
##############################

def test_labels_are_unique():
    """Двух сегментов с одной меткой быть не должно."""
    labels = create_labels_dict()
    assert len(set(labels.values())) == len(labels)


def test_labels_teeth_range():
    labels = create_labels_dict()
    assert labels['background'] == 0
    assert labels['tooth_11'] == 1
    assert labels['tooth_48'] == 32
    assert labels['implant'] == 33
    assert labels['koronka'] == 34
    assert labels['shtift'] == 35


def test_labels_flags_narrow_the_dict():
    stage2 = create_labels_dict(teeth=False, implants=True, diseases=False)
    assert set(stage2) == {'background', 'implant', 'koronka', 'shtift'}


def test_labels_cover_all_teeth():
    labels = create_labels_dict()
    teeth = [k for k in labels if k.startswith('tooth_')]
    assert len(teeth) == 32


##############################
# Словарь цветов             #
##############################

def test_seg_color_lookup_uses_tuples():
    """Ключ — кортеж RGB, а не строковое представление списка."""
    assert SEG_COLOR_TO_SEG_NAME[(30, 144, 255)] == 'implant'
    assert SEG_COLOR_TO_SEG_NAME[(250, 128, 114)] == 'koronka'


def test_vkladka_is_stored_as_shtift_but_remembered():
    """Вкладка попадает в маску как штифт, но исходное имя сохраняется."""
    assert SEG_COLOR_TO_SEG_NAME[(0, 204, 0)] == 'shtift'
    assert SEG_COLOR_TO_ORIGINAL_SEG_NAME[(0, 204, 0)] == 'vkladka'


##############################
# Матрица сопряжённости      #
##############################

def _make_pair():
    """Две маски с заранее известными пересечениями."""
    seg1 = np.zeros((10, 10, 10), np.int16)
    seg1[0:5, :, :] = 1        # tooth_11, 500 вокселей
    seg1[5:10, :, :] = 2       # tooth_12, 500 вокселей

    seg2 = np.zeros((10, 10, 10), np.int16)
    seg2[0:2, :, :] = 33       # implant, 200 вокселей, весь внутри tooth_11
    seg2[4:6, :, :] = 34       # koronka, 200: половина в tooth_11, половина в tooth_12
    return seg1, seg2


def test_confusion_counts_totals():
    seg1, seg2 = _make_pair()
    confusion = calc.confusion_counts(seg1, seg2, n_labels=41)

    assert confusion.sum(axis=1)[1] == 500      # объём tooth_11
    assert confusion.sum(axis=1)[2] == 500      # объём tooth_12
    assert confusion.sum(axis=0)[33] == 200     # объём implant
    assert confusion.sum(axis=0)[34] == 200     # объём koronka


def test_confusion_counts_intersections():
    seg1, seg2 = _make_pair()
    confusion = calc.confusion_counts(seg1, seg2, n_labels=41)

    assert confusion[1, 33] == 200   # implant целиком в tooth_11
    assert confusion[2, 33] == 0
    assert confusion[1, 34] == 100   # koronka пополам
    assert confusion[2, 34] == 100


def test_intersection_percentage_matches_manual_formula():
    """Процент считается от объёма сегмента 1-го этапа."""
    seg1, seg2 = _make_pair()
    confusion = calc.confusion_counts(seg1, seg2, n_labels=41)
    volume_tooth_11 = confusion.sum(axis=1)[1]

    percentage = 100.0 * confusion[1, 33] / volume_tooth_11
    assert percentage == pytest.approx(40.0)


def test_confusion_counts_ignores_background_only_voxels():
    """Воксели, пустые в обеих масках, в расчёт не попадают."""
    seg1 = np.zeros((8, 8, 8), np.int16)
    seg2 = np.zeros((8, 8, 8), np.int16)
    confusion = calc.confusion_counts(seg1, seg2, n_labels=41)
    assert confusion.sum() == 0


def test_search_order_prefers_own_then_fallback():
    order = calc._search_order('Егор', ['Анастасия', 'Владимир', 'Егор'])
    assert order == ['Егор', 'Анастасия', 'Владимир']


def test_search_order_without_own_annotations():
    order = calc._search_order('Егор', ['Анастасия', 'Владимир'])
    assert order == ['Анастасия', 'Владимир']


##############################
# Метрики согласованности    #
##############################

def test_dice_of_identical_masks_is_one():
    seg = np.zeros((10, 10, 10), np.int16)
    seg[2:6, 2:6, 2:6] = 33
    scores = analyze.pairwise_scores(seg, seg.copy(), n_labels=41)
    assert scores[33]['dice'] == pytest.approx(1.0)
    assert scores[33]['iou'] == pytest.approx(1.0)


def test_dice_of_half_overlap():
    """Два куба 10³ со сдвигом в половину: Dice = 0.5, IoU = 1/3."""
    seg_a = np.zeros((30, 30, 30), np.int16)
    seg_a[0:10, 0:10, 0:10] = 33
    seg_b = np.zeros((30, 30, 30), np.int16)
    seg_b[5:15, 0:10, 0:10] = 33

    scores = analyze.pairwise_scores(seg_a, seg_b, n_labels=41)
    assert scores[33]['dice'] == pytest.approx(0.5)
    assert scores[33]['iou'] == pytest.approx(1.0 / 3.0, rel=1e-4)


def test_dice_of_disjoint_masks_is_zero():
    seg_a = np.zeros((20, 20, 20), np.int16)
    seg_a[0:5, 0:5, 0:5] = 33
    seg_b = np.zeros((20, 20, 20), np.int16)
    seg_b[10:15, 10:15, 10:15] = 33

    scores = analyze.pairwise_scores(seg_a, seg_b, n_labels=41)
    assert scores[33]['dice'] == 0.0


def test_one_sided_segment_is_reported_not_skipped():
    """Сегмент, который разметил только один, должен попасть в результат."""
    seg_a = np.zeros((20, 20, 20), np.int16)
    seg_a[0:5, 0:5, 0:5] = 34
    seg_b = np.zeros((20, 20, 20), np.int16)

    scores = analyze.pairwise_scores(seg_a, seg_b, n_labels=41)
    assert scores[34]['voxels_a'] == 125
    assert scores[34]['voxels_b'] == 0
    assert scores[34]['dice'] == 0.0


##############################
# QC масок                   #
##############################

LABELS = create_labels_dict()
LABEL_TO_NAME = {int(v): k for k, v in LABELS.items() if k != 'background'}


def _analyze(seg3d, expected=('implant', 'koronka', 'shtift')):
    return analyze.analyze_single_mask(
        seg3d=seg3d,
        voxel_volume_mm3=1.0,
        label_to_name=LABEL_TO_NAME,
        expected_seg_names=list(expected),
        min_component_voxels=20)


def test_noise_component_is_detected():
    """Отдельный мазок в несколько вокселей — шум, а не второй имплант."""
    seg = np.zeros((30, 30, 30), np.int16)
    seg[0:10, 0:10, 0:10] = 33      # основной сегмент
    seg[25:27, 25:27, 25:27] = 33   # 8 вокселей в стороне

    rows, _ = _analyze(seg)
    implant = next(r for r in rows if r['seg_name'] == 'implant')
    assert implant['components'] == 2
    assert implant['noise_components'] == 1
    assert implant['noise_voxels'] == 8
    assert 'noise_components' in implant['flags']


def test_holes_are_counted():
    seg = np.zeros((30, 30, 30), np.int16)
    seg[5:15, 5:15, 5:15] = 33
    seg[9:11, 9:11, 9:11] = 0       # полость 2×2×2

    rows, _ = _analyze(seg)
    implant = next(r for r in rows if r['seg_name'] == 'implant')
    assert implant['hole_voxels'] == 8
    assert 'has_holes' in implant['flags']


def test_border_touch_is_detected():
    seg = np.zeros((30, 30, 30), np.int16)
    seg[0:5, 0:5, 0:5] = 33         # упирается в угол объёма

    rows, _ = _analyze(seg)
    implant = next(r for r in rows if r['seg_name'] == 'implant')
    assert implant['touches_border'] == 1


def test_empty_mask_is_flagged():
    seg = np.zeros((20, 20, 20), np.int16)
    _, summary = _analyze(seg)
    assert 'empty_mask' in summary['flags']
    assert summary['total_fg_voxels'] == 0


def test_unexpected_segment_is_flagged():
    """Зуб в разметке 2-го этапа — это лишний сегмент."""
    seg = np.zeros((20, 20, 20), np.int16)
    seg[0:5, 0:5, 0:5] = 1          # tooth_11
    _, summary = _analyze(seg)
    assert 'unexpected_segments' in summary['flags']
    assert 'tooth_11' in summary['unexpected_labels']


def test_missing_segments_are_information_not_an_error():
    """Отсутствие коронки — норма: флага быть не должно, а список — должен."""
    seg = np.zeros((20, 20, 20), np.int16)
    seg[0:5, 0:5, 0:5] = 33
    _, summary = _analyze(seg)
    assert 'koronka' in summary['missing_seg_names']
    assert summary['flags'] == ''


def test_volume_uses_voxel_size():
    seg = np.zeros((20, 20, 20), np.int16)
    seg[0:2, 0:2, 0:2] = 33         # 8 вокселей
    rows, _ = analyze.analyze_single_mask(
        seg3d=seg,
        voxel_volume_mm3=0.125,
        label_to_name=LABEL_TO_NAME,
        expected_seg_names=['implant'],
        min_component_voxels=20)
    assert rows[0]['volume_mm3'] == pytest.approx(1.0)


def test_voxel_volume_from_affine():
    affine = np.diag([0.4, 0.5, 0.2, 1.0])
    assert analyze.get_voxel_volume_mm3(affine) == pytest.approx(0.04)


##############################
# Обход директорий           #
##############################

def test_collect_masks_skips_service_dirs(tmp_path):
    """Директории с `_del_`, `_` и точкой в начале не обрабатываются."""
    for marker, patient in [
            ('Анастасия', 'pA'),
            ('Анастасия', '_del_pB'),
            ('Анастасия', '_pC'),
            ('_archive', 'pD')]:
        (tmp_path / marker / patient).mkdir(parents=True)
        (tmp_path / marker / patient / 'seg3d_filled.nii.gz').write_bytes(b'')

    masks = analyze.collect_masks(str(tmp_path), 'seg3d_filled.nii.gz')
    assert [(m['marker_id'], m['patient_id']) for m in masks] == [('Анастасия', 'pA')]


def test_collect_masks_reports_missing_file(tmp_path):
    (tmp_path / 'Егор' / 'pA').mkdir(parents=True)
    masks = analyze.collect_masks(str(tmp_path), 'seg3d_filled.nii.gz')
    assert masks[0]['file_exists'] == 0


##############################
# Таблицы ответов            #
##############################

def test_drop_trailing_empty_rows_keeps_shift():
    df = pd.DataFrame({'FIO': ['a', 'b', None, None, None, None]})
    trimmed = drop_trailing_empty_rows(df, 'FIO', idx_shift=3)
    assert len(trimmed) == 5


def test_load_answers_reads_every_xlsx_and_skips_temp_files(tmp_path):
    """Имя файла ответов больше не захардкожено — читаются все таблицы."""
    columns = ['ФИО', 'Сегмент'] + [f'{i}{j}' for i in range(1, 5) for j in range(1, 8)]

    def frame(fio):
        rows = list()
        for seg in ['имплант', 'коронка', 'штифт']:
            row = dict.fromkeys(columns)
            row['ФИО'] = fio if seg == 'имплант' else None
            row['Сегмент'] = seg
            row['11'] = 'Да' if seg == 'имплант' else None
            rows.append(row)
        return pd.DataFrame(rows, columns=columns)

    frame('Иванов Иван').to_excel(
        tmp_path / 'Проверка разметки.xlsx', sheet_name='Лист1', index=False)
    frame('Петров Пётр').to_excel(
        tmp_path / 'Проверка разметки 2.xlsx', sheet_name='Лист1', index=False)
    (tmp_path / '~$Проверка разметки.xlsx').write_bytes(b'garbage')

    answers = calc.load_answers(str(tmp_path))

    assert set(answers['FIO']) == {'иванов_иван', 'петров_пётр'}
    # ФИО протягивается вниз, ответы приводятся к нижнему регистру.
    assert (answers['11'] == 'да').sum() == 2


def test_load_answers_raises_on_empty_dir(tmp_path):
    with pytest.raises(FileNotFoundError):
        calc.load_answers(str(tmp_path))
