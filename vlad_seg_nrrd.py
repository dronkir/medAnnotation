# Перевод разметки Владимира в .seg.nrrd (шаг 2 из 2).
#
# Запускать в Python-консоли 3D Slicer 5.6.2 (View -> Python Console):
#   exec(open(r'<путь к этому файлу>', encoding='utf-8').read())
#
# Та же логика, что в 0_seg_nrrd_creator.py:
#   Segmentation.nrrd + _Segmentation.labels.txt -> Segmentation.seg.nrrd
# Отличия: путь уже задан; пациенты, у которых .seg.nrrd уже есть,
# пропускаются (Тискарева и уже обработанные при повторном запуске);
# порцию можно ограничить через START / STOP.

import os
import slicer
from time import time

ROOT_DIRPATH = r'D:\seg\vlad\Владимир'
START, STOP = 0, None   # например 0, 20 — обработать первых 20 пациентов

nrrd_filename = 'Segmentation.nrrd'
ctbl_filename = '_Segmentation.labels.txt'
out_filename = 'Segmentation.seg.nrrd'

done, skipped, errors = 0, 0, []
start_time = time()

for patient_id in sorted(os.listdir(ROOT_DIRPATH))[START:STOP]:
    patient_dir = os.path.join(ROOT_DIRPATH, patient_id)
    if not os.path.isdir(patient_dir):
        continue
    out_path = os.path.join(patient_dir, out_filename)
    if os.path.exists(out_path):
        print(f"--- {patient_id}: .seg.nrrd уже есть, пропускаю")
        skipped += 1
        continue

    print(f"\n##### {patient_id} #####")
    nrrd_path = os.path.join(patient_dir, nrrd_filename)
    ctbl_path = os.path.join(patient_dir, ctbl_filename)
    volume = color_table = segmentation = None
    try:
        if not os.path.exists(ctbl_path):
            raise FileNotFoundError(f"нет таблицы цветов {ctbl_path}")
        if not os.path.exists(nrrd_path):
            raise FileNotFoundError(f"нет маски {nrrd_path}")

        color_table = slicer.util.loadColorTable(ctbl_path)
        volume = slicer.util.loadLabelVolume(nrrd_path)
        volume.GetDisplayNode().SetAndObserveColorNodeID(color_table.GetID())

        segmentation = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode")
        segmentation.SetName("Segmentation")
        segmentation.CreateDefaultDisplayNodes()
        segmentation.SetReferenceImageGeometryParameterFromVolumeNode(volume)

        if not slicer.modules.segmentations.logic().ImportLabelmapToSegmentationNode(volume, segmentation):
            raise RuntimeError("не удалось импортировать labelmap")
        if not slicer.util.saveNode(segmentation, out_path):
            raise RuntimeError(f"не удалось сохранить {out_path}")

        done += 1
        print(f"[SUCCESS] {out_path}")
    except Exception as e:
        errors.append(patient_id)
        print(f"[ERROR] {patient_id}: {e}")
    finally:
        for node in (volume, color_table, segmentation):
            if node is not None:
                slicer.mrmlScene.RemoveNode(node)

print(f"\nСоздано: {done}, пропущено (уже было): {skipped}, ошибок: {len(errors)}")
if errors:
    print("С ошибками:", ", ".join(errors))
print(f"Время: {round((time() - start_time) / 60.0, 1)} мин.")