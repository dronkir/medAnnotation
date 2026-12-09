"""Management-команда: раскладывает локальные файлы разметчиков по задачам этапа.

Кладите файл как `studies/management/commands/import_annotations.py`,
логика — в `studies/imports.py`.

Структура входной директории:

    <корень>/<username разметчика>/<пациент>/Segmentation.seg.nrrd

Сначала всегда стоит посмотреть план:

    python manage.py import_annotations --root /data/nrrd --stage 2 --dry-run

Потом применить:

    python manage.py import_annotations --root /data/nrrd --stage 2

Подготовка локально, загрузка на сервере:

    # локально, на копии серверной базы: собрать только готовые файлы
    python manage.py import_annotations --root D:/разметка --stage 2 --collect-to D:/к_заливке
    # залить D:/к_заливке на сервер и там:
    python manage.py import_annotations --root /root/var/import --stage 2

Ещё примеры:
    python manage.py import_annotations --root /data/nrrd --stage 2,4 --dry-run   # искать на этапах 2 и 4
    python manage.py import_annotations --root /data/nrrd --stage 2 --annotator rasul
    python manage.py import_annotations --root /data/nrrd --stage 1 --pattern "*.nrrd"
    python manage.py import_annotations --root /data/nrrd --stage 2 --report plan.csv
"""

import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from studies.imports import (
    DEFAULT_PATTERN,
    Action,
    apply_plan,
    build_plan,
    collect_plan,
    write_report,
)
from studies.models import Stage


class Command(BaseCommand):
    help = 'Распределяет локальные файлы разметки <разметчик>/<пациент>/ по задачам этапа.'

    def add_arguments(self, parser):
        parser.add_argument('--root', required=True,
                            help='Корневая директория с папками разметчиков.')
        parser.add_argument('--stage', required=True, action='append',
                            help='ID этапа или его точное название. Несколько этапов — '
                                 'повторить флаг или через запятую: --stage 2,4. '
                                 'Пациент ищется среди задач всех указанных этапов.')
        parser.add_argument('--pattern', default=DEFAULT_PATTERN,
                            help=f'Маска файла разметки в папке пациента (по умолчанию {DEFAULT_PATTERN}).')
        parser.add_argument('--annotator', action='append', default=None,
                            help='Обработать только этого разметчика (можно несколько раз).')
        parser.add_argument('--pick-newest', action='store_true',
                            help='Если в папке пациента несколько разных файлов разметки, '
                                 'брать самый новый по дате изменения. Одинаковые копии '
                                 'объединяются всегда.')
        parser.add_argument('--replace-accepted', action='store_true',
                            help='Заменять и файлы, уже принятые экспертом (статус вернётся в UPLOADED).')
        parser.add_argument('--keep-status', action='store_true',
                            help='Не переводить задачу из «Новое» в «В работе» после загрузки файла.')
        parser.add_argument('--report', default=None,
                            help='Путь CSV-отчёта. По умолчанию import_annotations_<дата>.csv в текущей директории.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Только показать план, ничего не загружать.')
        parser.add_argument('--collect-to', default=None,
                            help='Скопировать готовые к загрузке файлы в эту (пустую) папку '
                                 'для заливки на сервер. База не меняется — режим всегда dry-run.')

    def _get_stage(self, value: str) -> Stage:
        stage = None
        if value.isdigit():
            stage = Stage.objects.filter(pk=int(value)).first()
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
        root = Path(opts['root']).expanduser()

        collect_to = Path(opts['collect_to']).expanduser() if opts['collect_to'] else None
        if collect_to is not None:
            opts['dry_run'] = True
            if collect_to.resolve().is_relative_to(root.resolve()):
                raise CommandError('Папка --collect-to не должна лежать внутри --root.')
            if collect_to.exists() and (not collect_to.is_dir() or any(collect_to.iterdir())):
                raise CommandError(f'Папка --collect-to не пуста: {collect_to}')

        try:
            items = build_plan(
                root=root,
                stage=stages,
                pattern=opts['pattern'],
                replace_accepted=opts['replace_accepted'],
                pick_newest=opts['pick_newest'],
                annotators=opts['annotator'],
            )
        except FileNotFoundError as exc:
            raise CommandError(str(exc)) from exc

        if not items:
            raise CommandError(f'В {root} не найдено ни одной папки пациента.')

        collected_bytes = None
        if collect_to is not None:
            collected_bytes = collect_plan(items, collect_to)
        elif not opts['dry_run']:
            apply_plan(items, advance_status=not opts['keep_status'])

        report = Path(opts['report'] or
                      f'import_annotations_{datetime.now():%Y%m%d_%H%M%S}.csv')
        write_report(items, report)

        self._print_summary(stages, items, opts['dry_run'])
        self.stdout.write(f'Отчёт: {report.resolve()}')

        if collect_to is not None:
            n = sum(1 for i in items if i.result == 'собран')
            self.stdout.write(self.style.SUCCESS(
                f'Собрано для заливки: {n} файлов, {collected_bytes / 1024 ** 2:.1f} МБ '
                f'→ {collect_to.resolve()}'))

    def _print_summary(self, stages, items, dry_run):
        title = 'План (dry-run, ничего не изменено)' if dry_run else 'Результат'
        names = ', '.join(f'{s.pk}: «{s.name}»' for s in stages)
        self.stdout.write(self.style.MIGRATE_HEADING(f'{title} — этапы {names}'))

        by_annotator = {}
        for item in items:
            by_annotator.setdefault(item.annotator_dir, Counter())[item.action] += 1
        for name, counts in by_annotator.items():
            self.stdout.write(
                f'  {name:<20} новых: {counts[Action.CREATE]:<4} '
                f'замен: {counts[Action.REPLACE]:<4} пропущено: {counts[Action.SKIP]}')

        if len(stages) > 1:
            per_stage = Counter(i.stage_name for i in items if i.action != Action.SKIP)
            self.stdout.write('По этапам:')
            for stage in stages:
                self.stdout.write(f'  {stage.pk}: {stage.name:<45} к загрузке: {per_stage[stage.name]}')

        chosen = sum(1 for i in items if i.note and i.action != Action.SKIP)
        if chosen:
            self.stdout.write(f'Папок с несколькими файлами, где файл выбран: {chosen} (колонка note в отчёте)')

        reasons = Counter(re.sub(r'«.*?»', '«…»', i.reason.split(':')[0])
                          for i in items if i.action == Action.SKIP)
        if reasons:
            self.stdout.write('Причины пропуска:')
            for reason, n in reasons.most_common():
                self.stdout.write(f'  {n:>5}  {reason}')

        errors = [i for i in items if i.result.startswith('ошибка')]
        for item in errors:
            self.stderr.write(self.style.ERROR(
                f'  {item.annotator_dir}/{item.patient_dir}: {item.result}'))

        done = sum(1 for i in items if i.result == 'ok')
        if not dry_run:
            style = self.style.SUCCESS if not errors else self.style.WARNING
            self.stdout.write(style(f'Загружено файлов: {done}, ошибок: {len(errors)}'))