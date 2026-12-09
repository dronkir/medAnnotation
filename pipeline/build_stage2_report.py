"""Собирает JSON для страницы отчёта по 2-му этапу (`/dashboard/reports/stage2/`).

Источники — те же файлы, что и у `2_calc_intersections.py`:
- таблицы ответов врачей из `ANSWERS_DIRPATH`;
- реестр снимков `IMG_REGISTRY_FILEPATH` (листы по разметчикам).

Запуск:
    python build_stage2_report.py --out /root/var/Prod/med_annotation/reports_data/stage2_report.json
    python build_stage2_report.py --answers ./Проверка_разметки --registry ./Реестр.xlsx --out ./stage2_report.json
"""

import argparse
import itertools
import json
import os
import re
import sys
import unicodedata
from collections import Counter

import pandas as pd

# Ответы врачей: (файл, лист, пачка). Порядок = приоритет при повторе ФИО.
ANSWER_SHEETS = [
    ('Проверка разметки 1 пачка 2 этап.xlsx', 'Лист1', 1),
    ('Проверка разметки 1 пачка 2 этап.xlsx', 'Лист2', 1),
    ('Проверка разметки коронки 2 этап.xlsx', 'Лист2', 2),
]
# Старая таблица: в эталон не идёт, используется только для поиска расхождений.
LEGACY_SHEETS = [('Проверка разметки.xlsx', 'Лист1')]

# Листы реестра с папками разметчиков и столбцы с ФИО «как в ответах врачей».
ANNOTATOR_SHEETS = ['Анастасия', 'Владимир', 'Егор', 'Расул']

SEG_RU_TO_KEY = {'Коронка': 'crown', 'Штифт': 'pin', 'Имплант': 'implant'}

# Опечатки в ФИО, из-за которых папка разметчика не сходится с ответами врачей.
# Ключ и значение — в нормализованном виде (см. `norm`).
NAME_ALIASES = {
    'заболодский александр николаевич': 'заболотский александр николаевич',
    'повеликина надежда сергеевна': 'повелкина надежда сергеевнаа',
    'тетерятник маргарита алексеевна': 'тетеряткин маргарита алексеевна',
    'agaeva ajnura gadzhigusejn kyzy': 'агаева айнура',
    'agaeva ajnura gadzhigusejn': 'агаева айнура',
    'andreev aleksandr gennad evich': 'андреев александр геннадьевич',
    'andreev aleksandr vasil evich': 'андреев александр васильевич',
}


def norm(value):
    """Приводит ФИО к ключу: NFC, нижний регистр, ё→е, одиночные пробелы."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = unicodedata.normalize('NFC', str(value)).lower().replace('ё', 'е')
    text = ' '.join(text.split())
    return text or None


def folder_key(folder_name):
    """Ключ из имени папки: без даты исследования, даты рождения и метки Google Drive."""
    f = re.sub(r'-\d{8}T.*', '', str(folder_name))
    f = re.sub(r'^\d{8}_', '', f)
    f = re.sub(r'_\d{4}_\d\d?_\d\d?.*', '', f)
    return norm(f.replace('_', ' '))


def parse_answers(filepath, sheet, src):
    """Разворачивает таблицу ответов в длинный вид: пациент × сегмент × зуб."""
    df = pd.read_excel(filepath, sheet_name=sheet, header=None)
    teeth = [str(int(t)) for t in df.iloc[0, 2:]]
    rows, fio, block = [], None, -1
    for i in range(1, len(df)):
        r = df.iloc[i]
        if pd.isna(r[1]):  # строка с ФИО открывает блок из трёх строк
            block += 1
            fio = str(r[0]).strip() if pd.notna(r[0]) else None
            continue
        seg = str(r[1]).strip()
        for tooth, v in zip(teeth, r[2:]):
            rows.append({'src': src, 'fio': fio, 'key': norm(fio), 'seg': seg, 'tooth': tooth,
                         'yes': int(str(v).strip().lower() == 'да')})
    out = pd.DataFrame(rows)
    return out[out['key'].notna()]


def build(answers_dir, registry_path):
    # --- эталон ---
    frames, seen = [], set()
    parsed = {}
    for filename, sheet, batch in ANSWER_SHEETS:
        df = parse_answers(os.path.join(answers_dir, filename), sheet, f'{filename} / {sheet}')
        parsed[(filename, sheet)] = df
        keep = df[~df['key'].isin(seen)].copy()
        keep['batch'] = batch
        seen |= set(df['key'])
        frames.append(keep)
    ref = pd.concat(frames)
    ref['s'] = ref['seg'].map(SEG_RU_TO_KEY)

    patients = []
    for (key, fio, batch), g in ref.groupby(['key', 'fio', 'batch']):
        patients.append({'key': key, 'fio': fio, 'batch': int(batch), 'teeth': {
            s: sorted(g[(g['s'] == s) & (g['yes'] == 1)]['tooth'].tolist()) for s in SEG_RU_TO_KEY.values()}})
    docset = {p['key'] for p in patients}

    # --- расхождения между таблицами ---
    for filename, sheet in LEGACY_SHEETS:
        path = os.path.join(answers_dir, filename)
        if os.path.isfile(path):
            parsed[(filename, sheet)] = parse_answers(path, sheet, filename)
    diffs = []
    for (ka, a), (kb, b) in itertools.combinations(parsed.items(), 2):
        m = a.merge(b, on=['key', 'seg', 'tooth'])
        for _, r in m[m['yes_x'] != m['yes_y']].iterrows():
            diffs.append({'fio': r['fio_x'].strip(), 'seg': r['seg'], 'tooth': r['tooth'],
                          'a': r['src_x'], 'av': int(r['yes_x']), 'b': r['src_y'], 'bv': int(r['yes_y'])})

    # --- покрытие разметчиками ---
    reg = pd.read_excel(registry_path, sheet_name=None)
    batch1 = reg.get('1 пачка')
    lat2doc = {}
    if batch1 is not None:
        for _, r in batch1.iterrows():
            doc = norm(r.iloc[2])
            for src in (r.iloc[0], folder_key(r.iloc[1])):
                if norm(src):
                    lat2doc[norm(src)] = doc
    by_two_words = {}
    for k in docset:
        by_two_words.setdefault(' '.join(k.split()[:2]), []).append(k)

    ann, ann_keys = {}, {}
    for sheet in ANNOTATOR_SHEETS:
        if sheet not in reg:
            print(f'!!! В реестре нет листа {sheet!r} !!!')
            continue
        d = reg[sheet]
        cols = list(d.columns)
        keys, unmatched = set(), []
        for _, r in d.iterrows():
            cands = [norm(r[c]) for c in cols[1:] if 'Коммент' not in str(c)]
            cands += [folder_key(r[cols[0]])]
            cands = [NAME_ALIASES.get(c, c) for c in cands if c]
            cands += [lat2doc[c] for c in cands if lat2doc.get(c)]
            hit = next((c for c in cands if c in docset), None)
            if not hit:  # фамилия + имя, если такое сочетание в эталоне единственное
                for c in cands:
                    same = by_two_words.get(' '.join(c.split()[:2]))
                    if same and len(same) == 1:
                        hit = same[0]
                        break
            if hit:
                keys.add(hit)
            else:
                unmatched.append(str(r[cols[0]]))
        ann_keys[sheet] = keys
        ann[sheet] = {'total': len(d), 'in_ref': len(keys), 'unmatched': unmatched}

    for p in patients:
        p['anns'] = [a for a, ks in ann_keys.items() if p['key'] in ks]
        p['n_ann'] = len(p['anns'])
        del p['key']

    pair = {f'{a}|{b}': len(ann_keys[a] & ann_keys[b]) for a, b in itertools.combinations(ann_keys, 2)}
    cover = Counter(p['n_ann'] for p in patients)

    return {'patients': patients, 'diffs': diffs, 'ann': ann,
            'cover': {str(k): v for k, v in cover.items()}, 'pair': pair}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--answers', help='Директория с таблицами ответов врачей.')
    parser.add_argument('--registry', help='Реестр снимков (xlsx).')
    parser.add_argument('--out', required=True, help='Куда записать JSON.')
    args = parser.parse_args(argv)

    answers, registry = args.answers, args.registry
    if not (answers and registry):
        from constants import ANSWERS_DIRPATH, IMG_REGISTRY_FILEPATH
        answers = answers or ANSWERS_DIRPATH
        registry = registry or IMG_REGISTRY_FILEPATH

    report = build(answers, registry)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    tmp = args.out + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False)
    os.replace(tmp, args.out)  # атомарно: страница не увидит недописанный файл

    print(f"Пациентов в эталоне: {len(report['patients'])}; "
          f"расхождений в ответах: {len(report['diffs'])}; JSON: {args.out}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
