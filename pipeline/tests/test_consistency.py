"""Тесты `4_analyze_consistency.py` на маленьких синтетических масках."""

import importlib.util
import json
import sys
from pathlib import Path

import nibabel as nib
import numpy as np
import pandas as pd
import pytest

PIPELINE_ROOT = Path(__file__).resolve().parent.parent
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

_spec = importlib.util.spec_from_file_location(
    'analyze_consistency_module', PIPELINE_ROOT / '4_analyze_consistency.py')
consistency = importlib.util.module_from_spec(_spec)
sys.modules['analyze_consistency_module'] = consistency
_spec.loader.exec_module(consistency)

IMPLANT = 33
KORONKA = 34
SHAPE = (4, 5, 20)


def _mask(**ranges):
    """Маска SHAPE, где метка ставится в строку [0, 0, a:b]: label=(a, b)."""
    arr = np.zeros(SHAPE, dtype=np.uint8)
    names = {'implant': IMPLANT, 'koronka': KORONKA}
    for name, (a, b) in ranges.items():
        arr[0, 0, a:b] = names[name]
    return arr


def _save(root, marker, patient, arr):
    d = root / marker / patient
    d.mkdir(parents=True)
    nib.save(nib.Nifti1Image(arr, np.eye(4)), str(d / 'seg3d_filled.nii.gz'))


def _run(root, tmp_path, *extra):
    reports = tmp_path / 'reports'
    out = tmp_path / 'out.json'
    code = consistency.main([
        '--source', str(root), '--reports', str(reports), '--json-out', str(out), *extra])
    assert code == 0
    xlsx = next(reports.glob('consistency_*.xlsx'))
    return json.loads(out.read_text(encoding='utf-8')), pd.read_excel(xlsx, sheet_name=None)


def _group(sheets, patient, seg):
    df = sheets['group_iou']
    return df[(df['patient_key'] == patient) & (df['seg_name'] == seg)].iloc[0]


def test_group_scores_three_masks():
    a = _mask(implant=(0, 10))
    b = _mask(implant=(5, 15))
    c = _mask(implant=(5, 10))
    scores = consistency.group_scores([a, b, c])
    assert scores[IMPLANT]['intersection'] == 5
    assert scores[IMPLANT]['union'] == 15
    assert scores[IMPLANT]['iou'] == pytest.approx(1 / 3)
    assert scores[IMPLANT]['marked_by'] == [0, 1, 2]


def test_group_scores_segment_missed_by_one():
    scores = consistency.group_scores([_mask(implant=(0, 4), koronka=(10, 12)), _mask(implant=(0, 4))])
    assert scores[IMPLANT]['iou'] == 1.0
    assert scores[KORONKA]['iou'] == 0.0
    assert scores[KORONKA]['marked_by'] == [0]


def test_group_scores_works_in_chunks(monkeypatch):
    monkeypatch.setattr(consistency, 'CHUNK_VOXELS', 1)
    a = np.zeros(SHAPE, dtype=np.uint8)
    b = np.zeros(SHAPE, dtype=np.uint8)
    a[:, 0, 0:4] = IMPLANT
    b[:, 0, 2:4] = IMPLANT
    scores = consistency.group_scores([a, b])
    assert scores[IMPLANT]['intersection'] == 8
    assert scores[IMPLANT]['union'] == 16


def test_end_to_end(tmp_path):
    root = tmp_path / 'seg'
    _save(root, 'Анна', 'Petrov', _mask(implant=(0, 10)))
    _save(root, 'Борис', 'petrov', _mask(implant=(5, 15)))
    # Другой пациент, чьё имя кончается на «petrov»: в исходном скрипте
    # он склеивался с Petrov через endswith.
    _save(root, 'Анна', 'A_Petrov', _mask(implant=(0, 10)))
    # Один разметчик — пропуск, а не IoU = 100%.
    _save(root, 'Анна', 'Solo', _mask(implant=(0, 10)))
    # Разный размер — пропуск маски, а не падение.
    _save(root, 'Анна', 'Sidorov', _mask(koronka=(0, 6)))
    _save(root, 'Борис', 'Sidorov', _mask(koronka=(0, 6)))
    _save(root, 'Вера', 'Sidorov', np.zeros((2, 2, 2), dtype=np.uint8))
    # Нет файла маски.
    (root / 'Вера' / 'Ivanov').mkdir(parents=True)
    _save(root, 'Анна', 'Ivanov', _mask(implant=(0, 3)))

    report, sheets = _run(root, tmp_path)

    row = _group(sheets, 'petrov', 'implant')
    assert row['n_markers'] == 2
    assert row['iou'] == pytest.approx(0.3333, abs=1e-4)
    assert 'a_petrov' not in set(sheets['group_iou']['patient_key'])

    sid = _group(sheets, 'sidorov', 'koronka')
    assert sid['iou'] == 1.0 and sid['n_markers'] == 2

    reasons = {(r['patient_key'], r['reason']) for r in report['skipped']}
    assert ('solo', 'один разметчик') in reasons
    assert ('a_petrov', 'один разметчик') in reasons
    assert ('sidorov', 'размер не совпадает') in reasons
    assert ('ivanov', 'нет файла маски') in reasons
    assert ('ivanov', 'меньше двух читаемых масок') in reasons

    # Страница: худший пациент первым, низкий IoU помечен.
    assert report['patients'][0]['patient'] == 'petrov'
    seg = report['patients'][0]['segments'][0]
    assert seg['low'] is True
    assert seg['worst_pair'] == ['Анна', 'Борис']
    assert {s['seg'] for s in report['segments']} == {'implant', 'koronka'}


def test_pair_without_segment_is_not_zero(tmp_path):
    """Сегмент, которого нет ни у кого из пары, не даёт этой паре IoU = 0."""
    root = tmp_path / 'seg'
    _save(root, 'Анна', 'P1', _mask(implant=(0, 5), koronka=(10, 12)))
    _save(root, 'Борис', 'P1', _mask(implant=(0, 5)))
    _save(root, 'Вера', 'P1', _mask(implant=(0, 5)))
    _, sheets = _run(root, tmp_path)
    pairs = sheets['pairs']
    koronka = pairs[pairs['seg_name'] == 'koronka']
    assert set(zip(koronka['marker_a'], koronka['marker_b'], strict=True)) == {('Анна', 'Борис'), ('Анна', 'Вера')}
    assert (koronka['both_present'] == 0).all()


def test_same_marker_two_folders_kept_apart(tmp_path):
    root = tmp_path / 'seg'
    _save(root, 'Анна', 'P1', _mask(implant=(0, 5)))
    _save(root, 'Анна', 'p1 ', _mask(implant=(0, 5)))
    _save(root, 'Борис', 'P1', _mask(implant=(0, 5)))
    report, _ = _run(root, tmp_path)
    assert len(report['patients'][0]['markers']) == 3
