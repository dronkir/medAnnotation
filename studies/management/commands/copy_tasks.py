"""Management-команда: создаёт на других этапах задачи по тем же снимкам.

Кладите файл как `studies/management/commands/copy_tasks.py`.

Новые задачи — чистые: статус по умолчанию («Новое»), без файлов разметки
и без отметок. Описание задачи переносится. Снимки, которые уже есть
на целевом этапе, пропускаются, поэтому повторный запуск ничего не задваивает.

Примеры:
    python manage.py copy_tasks --list
    python manage.py copy_tasks --from 2 --to 5 6 --dry-run
    python manage.py copy_tasks --from 2 --to 5 6
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from studies.models import Stage, StageStudy


class Command(BaseCommand):
    help = 'Создаёт на других этапах задачи по снимкам указанного этапа.'

    def add_arguments(self, parser):
        parser.add_argument('--list', action='store_true', help='Показать этапы и выйти.')
        parser.add_argument('--from', dest='source', type=int, help='ID этапа-источника.')
        parser.add_argument('--to', dest='targets', type=int, nargs='+', help='ID целевых этапов.')
        parser.add_argument('--no-description', action='store_true',
                            help='Не переносить описание задачи.')
        parser.add_argument('--dry-run', action='store_true', help='Показать план и откатить.')

    def handle(self, *args, **options):
        if options['list'] or not options['source']:
            self.print_stages()
            if not options['list']:
                raise CommandError('Укажите --from <ID> и --to <ID> [<ID> ...].')
            return
        if not options['targets']:
            raise CommandError('Укажите --to <ID> [<ID> ...].')

        source = self.get_stage(options['source'])
        targets = [self.get_stage(pk) for pk in dict.fromkeys(options['targets'])]
        if any(t.pk == source.pk for t in targets):
            raise CommandError('Этап-источник не может быть среди целевых.')

        tasks = list(StageStudy.objects.filter(stage=source).select_related('study').order_by('pk'))
        self.stdout.write(f'Источник: [{source.pk}] {source.name} — задач {len(tasks)}.')

        with transaction.atomic():
            for target in targets:
                present = set(StageStudy.objects.filter(stage=target).values_list('study_id', flat=True))
                new = [
                    StageStudy(
                        stage=target, study=task.study,
                        description='' if options['no_description'] else task.description)
                    for task in tasks if task.study_id not in present
                ]
                StageStudy.objects.bulk_create(new)
                self.stdout.write(
                    f'  [{target.pk}] {target.name}: создано {len(new)}, '
                    f'уже было {len(tasks) - len(new)}, '
                    f'теперь задач {len(present) + len(new)}.')
            if options['dry_run']:
                transaction.set_rollback(True)
                self.stdout.write(self.style.WARNING('Режим --dry-run: изменения откачены.'))
            else:
                self.stdout.write(self.style.SUCCESS('Готово.'))

    def get_stage(self, pk):
        try:
            return Stage.objects.get(pk=pk)
        except Stage.DoesNotExist:
            raise CommandError(f'Этапа с ID {pk} нет. Список: --list') from None

    def print_stages(self):
        self.stdout.write('ID   задач  этап')
        for stage in Stage.objects.order_by('order', 'pk'):
            self.stdout.write(f'{stage.pk:<4} {stage.stage_studies.count():>5}  {stage.name}')