from pathlib import Path
from studies.imports import normalize_text
from studies.models import Stage

ROOT = Path(r"D:\Снимки_разметка")
folders = {normalize_text(p.name) for a in ROOT.iterdir() if a.is_dir()
           for p in a.iterdir() if p.is_dir()}
print("папок пациентов (уникальных):", len(folders))
for s in Stage.objects.order_by("id"):
    titles = {normalize_text(t) for t in s.stage_studies.values_list("study__title", flat=True)}
    print(f"{s.id} {s.name}: задач {len(titles)}, совпало {len(folders & titles)}")

any_titles = sorted({normalize_text(t) for t in
                     Stage.objects.get(id=5).stage_studies.values_list("study__title", flat=True)})
print("\nпримеры задач этапа 5:", [t for t in any_titles if not t.startswith("noname")][:5])
print("примеры папок:", sorted(folders)[:5])