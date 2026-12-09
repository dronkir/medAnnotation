"""Management-команда: переносит загруженные файлы разметки с одного этапа на другой.

Кладите файл как `studies/management/commands/move_annotation_files.py`.

Каждая запись `StageStudyFile` с этапа `--from-stage` перепривязывается к задаче
этапа `--to-stage` с тем же снимком (`Study`). Сам файл в хранилище не трогается
и не копируется — меняется только ссылка на задачу.

Пропускается (с причиной):
- на целевом этапе нет задачи с этим снимком;
- у этого разметчика на целевой задаче уже есть файл.

Без `--confirm` только показывает, что будет сделано:

    python manage.py move_annotation_files --from-stage 4 --to-stage 5 --annotator Анастасия --annotator Расул
    python manage.py move_annotation_files --from-stage 4 --to-stage 5 --annotator Анастасия --annotator Расул --confirm
"""

from collections import Counter

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from studies.models import Stage, StageStudy, StageStudyFile, StageStudyStatus


class Command(BaseCommand):
    help = 'Переносит файлы разметки на задачи другого этапа с тем же снимком.'

    def add_arguments(self, parser):
        parser.add_argument('--from-stage', type=int, required=True)
        parser.add_argument('--to-stage', type=int, required=True)
        parser.add_argument('--annotator', action='append', default=None,
                            help='Только файлы этого разметчика (можно несколько раз).')
        parser.add_argument('--reset-source-status', action='store_true',
                            help='Задачам исходного этапа, у которых после переноса не осталось '
                                 'файлов и статус «В работе», вернуть «Новое».')
        parser.add_argument('--confirm', action='store_true',
                            help='Выполнить перенос. Без флага — только отчёт.')

    def handle(self, *args, **opts):
        try:
            src = Stage.objects.get(pk=opts['from_stage'])
            dst = Stage.objects.get(pk=opts['to_stage'])
        except Stage.DoesNotExist as exc:
            raise CommandError('Этап не найден') from exc
        if src.pk == dst.pk:
            raise CommandError('Этапы совпадают')

        files = StageStudyFile.objects.filter(stage_study__stage=src).select_related(
            'stage_study__study', 'annotator')
        if opts['annotator']:
            files = files.filter(annotator__username__in=opts['annotator'])
        files = list(files)

        targets = {ss.study_id: ss for ss in StageStudy.objects.filter(stage=dst)}
        taken = set(StageStudyFile.objects.filter(stage_study__stage=dst)
                    .values_list('stage_study__study_id', 'annotator_id'))

        moves, skipped = [], []
        for f in files:
            study = f.stage_study.study
            target = targets.get(study.pk)
            if target is None:
                skipped.append((f, 'на целевом этапе нет задачи с этим снимком'))
            elif (study.pk, f.annotator_id) in taken:
                skipped.append((f, 'у разметчика уже есть файл на целевой задаче'))
            else:
                moves.append((f, target))
                taken.add((study.pk, f.annotator_id))

        mode = 'ПЕРЕНОС' if opts['confirm'] else 'Проверка (ничего не изменено)'
        self.stdout.write(self.style.MIGRATE_HEADING(f'{mode}: «{src.name}» → «{dst.name}»'))
        by_user = Counter(f.annotator.username for f, _ in moves)
        for name, n in sorted(by_user.items()):
            self.stdout.write(f'  {name:<20} к переносу: {n}')
        self.stdout.write(f'Всего к переносу: {len(moves)}, пропущено: {len(skipped)}')
        for f, reason in skipped:
            self.stdout.write(f'  ПРОПУСК {f.annotator.username} | {f.stage_study.study.title} | {reason}')

        if not opts['confirm']:
            self.stdout.write('Для переноса повторите команду с --confirm.')
            return

        source_tasks = {f.stage_study_id for f, _ in moves}
        with transaction.atomic():
            for f, target in moves:
                f.stage_study = target
                f.save(update_fields=['stage_study'])
                if target.status == StageStudyStatus.NEW:
                    target.status = StageStudyStatus.IN_PROGRESS
                    target.save(update_fields=['status'])

            reset = 0
            if opts['reset_source_status']:
                reset = (StageStudy.objects
                         .filter(pk__in=source_tasks, status=StageStudyStatus.IN_PROGRESS,
                                 files__isnull=True)
                         .update(status=StageStudyStatus.NEW))

        self.stdout.write(self.style.SUCCESS(f'Перенесено: {len(moves)}'))
        if opts['reset_source_status']:
            self.stdout.write(f'Задач исходного этапа возвращено в «Новое»: {reset}')