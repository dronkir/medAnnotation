"""Management-команда: заполняет матрицы эксперта по таблицам ответов врачей.

Кладите файл как `studies/management/commands/import_expert_marks.py`,
логика — в `studies/expert_marks.py`.

Сначала всегда смотреть план:

    python manage.py import_expert_marks --stage 2,5 --expert doctor \\
        --answers "/root/import/Проверка_разметки" \\
        --registry "/root/import/Реестр снимков Интан.xlsx" --dry-run

Потом то же без --dry-run.

`--answers` принимает папку (читаются все .xlsx, кроме ~$-файлов Excel)
или отдельные файлы; флаг можно повторить.

Ещё примеры:
    ... --diagnosis "Коронка=Коронки" --diagnosis "Штифт=Штифты/вкладки"
    ... --replace          # переписать матрицы, которые эксперт уже начал
    ... --all-scans        # ответ врача на все снимки пациента с этим ФИО
    ... --report plan.csv
"""

import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from studies.expert_marks import (
    Action,
    apply_plan,
    build_plan,
    load_answers,
    load_registry,
    resolve_diagnoses,
    write_report,
)
from studies.models import Stage


def _answer_files(values: list[str]) -> list[Path]:
    files: list[Path] = []
    for raw in values:
        path = Path(raw).expanduser()
        if path.is_dir():
            files.extend(sorted(p for p in path.iterdir()
                                if p.suffix.lower() == '.xlsx' and not p.name.startswith('~$')))
        elif path.is_file():
            files.append(path)
        else:
            raise CommandError(f'Не найдено: {path}')
    if not files:
        raise CommandError('Не найдено ни одной таблицы ответов .xlsx')
    return files


class Command(BaseCommand):
    help = 'Заполняет матрицы эксперта (отметки зубов) по таблицам ответов врачей.'

    def add_arguments(self, parser):
        parser.add_argument('--stage', required=True, action='append',
                            help='ID этапа или точное название. Несколько — через запятую: --stage 2,5.')
        parser.add_argument('--expert', required=True,
                            help='username эксперта, от имени которого ставятся отметки (роль EXPERT).')
        parser.add_argument('--answers', required=True, action='append',
                            help='Папка с таблицами ответов врачей или отдельный .xlsx (можно повторять).')
        parser.add_argument('--registry', required=True,
                            help='Реестр снимков (Реестр снимков Интан.xlsx).')
        parser.add_argument('--diagnosis', action='append', default=[],
                            help='Сопоставление «название в таблице=текст диагноза на сайте», '
                                 'если они различаются. Можно повторять.')
        parser.add_argument('--replace', action='store_true',
                            help='Приводить к ответу врача и матрицы, где у эксперта уже есть отметки.')
        parser.add_argument('--all-scans', action='store_true',
                            help='Если у ФИО в реестре несколько снимков, заполнить все.')
        parser.add_argument('--report', default=None,
                            help='Путь CSV-отчёта. По умолчанию import_expert_marks_<дата>.csv.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Только показать план, ничего не записывать.')

    def _get_stage(self, value: str) -> Stage:
        stage = Stage.objects.filter(pk=int(value)).first() if value.isdigit() else None
        if stage is None:
            matches = list(Stage.objects.filter(name=value))
            if len(matches) > 1:
                raise CommandError(f'Несколько этапов с названием «{value}», укажите ID.')
            stage = matches[0] if matches else None
        if stage is None:
            names = ', '.join(f'{s.pk}: {s.name}' for s in Stage.objects.order_by('order'))
            raise CommandError(f'Этап «{value}» не найден. Есть: {names}')
        return stage

    def handle(self, *args, **opts):
        values = [v.strip() for raw in opts['stage'] for v in str(raw).split(',') if v.strip()]
        stages = list({s.pk: s for s in (self._get_stage(v) for v in values)}.values())

        User = get_user_model()
        expert = User.objects.filter(username=opts['expert']).first()
        if expert is None:
            raise CommandError(f'Нет пользователя «{opts["expert"]}».')
        if expert.role != User.Roles.EXPERT:
            raise CommandError(
                f'У «{expert.username}» роль {expert.role}. Матрицу на сайте заполняет '
                f'только EXPERT — иначе отметки не увидеть и не поправить.')

        overrides = {}
        for raw in opts['diagnosis']:
            if '=' not in raw:
                raise CommandError(f'--diagnosis ждёт «название=текст», получено: {raw}')
            src, dst = raw.split('=', 1)
            overrides[src.strip()] = dst.strip()

        registry_path = Path(opts['registry']).expanduser()
        if not registry_path.is_file():
            raise CommandError(f'Не найден реестр: {registry_path}')

        files = _answer_files(opts['answers'])
        answers, read_errors = load_answers(files)
        registry = load_registry(registry_path)
        if not answers:
            raise CommandError('В таблицах ответов не найдено ни одного ФИО.')

        diag_keys = {d for a in answers.values() for d, _ in a.marks}
        try:
            diagnoses_by_stage = {s.pk: resolve_diagnoses(s, diag_keys, overrides) for s in stages}
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        items, unmatched = build_plan(
            stages, expert, answers, registry, diagnoses_by_stage,
            replace=opts['replace'], all_scans=opts['all_scans'])

        if not opts['dry_run']:
            apply_plan(items, expert)

        report = Path(opts['report'] or f'import_expert_marks_{datetime.now():%Y%m%d_%H%M%S}.csv')
        write_report(items, unmatched, read_errors, report)

        self._summary(stages, files, answers, items, unmatched, read_errors, opts['dry_run'], expert)
        self.stdout.write(f'Отчёт: {report.resolve()}')

    def _summary(self, stages, files, answers, items, unmatched, read_errors, dry_run, expert):
        title = 'План (dry-run, ничего не изменено)' if dry_run else 'Результат'
        self.stdout.write(self.style.MIGRATE_HEADING(f'{title} — эксперт {expert.username}'))
        self.stdout.write(f'Таблиц ответов: {len(files)}, пациентов в них: {len(answers)}')

        for stage in stages:
            own = [i for i in items if i.stage_name == stage.name]
            c = Counter(i.action for i in own)
            marks = sum(i.marks_count for i in own if i.action != Action.SKIP)
            self.stdout.write(
                f'  {stage.pk}: {stage.name:<45} задач: {len(own):<4} заполнить: {c[Action.CREATE]:<4} '
                f'переписать: {c[Action.REPLACE]:<4} пропуск: {c[Action.SKIP]:<4} отметок: {marks}')

        reasons = Counter(re.sub(r'[:(].*', '', i.reason).strip()
                          for i in items if i.action == Action.SKIP)
        if reasons:
            self.stdout.write('Причины пропуска задач:')
            for reason, n in reasons.most_common():
                self.stdout.write(f'  {n:>5}  {reason}')
        if unmatched:
            self.stdout.write(f'Ответов врачей без задачи на этих этапах: {len(unmatched)} (в конце отчёта)')
        if read_errors:
            self.stderr.write(self.style.WARNING(f'Замечаний при чтении таблиц: {len(read_errors)}'))
            for err in read_errors[:10]:
                self.stderr.write(f'  {err}')

        errors = [i for i in items if i.result.startswith('ошибка')]
        for item in errors:
            self.stderr.write(self.style.ERROR(f'  {item.study_title}: {item.result}'))
        if not dry_run:
            done = sum(1 for i in items if i.result.startswith('ok'))
            style = self.style.SUCCESS if not errors else self.style.WARNING
            self.stdout.write(style(f'Заполнено матриц: {done}, ошибок: {len(errors)}'))
