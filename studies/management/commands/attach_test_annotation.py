"""Management-команда: одна тестовая разметка на все задачи всех разметчиков.

Нужна, чтобы проверить скачивание и массовую выгрузку на полном объёме,
не дожидаясь, пока разметчики загрузят настоящие файлы.

Положить как `studies/management/commands/attach_test_annotation.py`
(рядом с export_annotations.py).

Как пользоваться:
    1. Загрузите через веб-интерфейс одну разметку в любую задачу
       (под любым разметчиком) и посмотрите id записи StageStudyFile,
       например в админке или командой --list-sources.
    2. Посмотрите, что будет сделано (по умолчанию ничего не пишется):
           python manage.py attach_test_annotation --from-file 17
    3. Примените:
           python manage.py attach_test_annotation --from-file 17 --apply
    4. Откатите, когда тест закончен:
           python manage.py attach_test_annotation --rollback --apply

Что делает:
    Для каждой пары «задача (StageStudy) × разметчик» создаёт запись
    StageStudyFile, которая ссылается на ТОТ ЖЕ файл в хранилище, что и
    исходная. Файл не копируется: 300 задач × 4 разметчика не превратятся
    в 1200 копий на диске.

    Уже существующие записи (настоящие загрузки) не трогаются, если не
    указан --overwrite. Id всех созданных записей сохраняются в JSON-журнал,
    по которому --rollback удаляет ровно их и ничего больше.

Осторожно:
    Все созданные записи указывают на один файл. Не удаляйте их по одной
    через админку, пока тест не откатан: если в проекте настроено удаление
    файла вместе с записью (сигнал post_delete, django-cleanup), пропадёт
    файл у всех. Откат удаляет записи через queryset.delete() и сам файл
    не трогает.
"""

import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from studies.models import StageStudy, StageStudyFile

User = get_user_model()

DEFAULT_JOURNAL = 'attach_test_annotation_journal.json'
TEST_COMMENT = '[TEST] тестовая разметка для проверки выгрузки'


class Command(BaseCommand):
    help = 'Привязывает одну загруженную разметку ко всем задачам всех разметчиков (для теста).'

    def add_arguments(self, parser):
        parser.add_argument('--from-file', type=int,
                            help='id записи StageStudyFile, чей файл распространяем.')
        parser.add_argument('--stage', type=int, default=None,
                            help='Только задачи этого этапа (id). По умолчанию все этапы.')
        parser.add_argument('--annotator', action='append', default=None,
                            help='Username разметчика; можно указать несколько раз. '
                                 'По умолчанию все пользователи с ролью ANNOTATOR.')
        parser.add_argument('--overwrite', action='store_true',
                            help='Заменить файл и в уже существующих записях (настоящих загрузках).')
        parser.add_argument('--apply', action='store_true',
                            help='Реально записать в БД. Без флага только показывает план.')
        parser.add_argument('--rollback', action='store_true',
                            help='Откатить всё, что записано в журнал.')
        parser.add_argument('--journal', default=DEFAULT_JOURNAL,
                            help=f'Путь к журналу (по умолчанию {DEFAULT_JOURNAL}).')
        parser.add_argument('--list-sources', action='store_true',
                            help='Показать последние загруженные файлы и выйти.')

    # ------------------------------------------------------------------ #

    def handle(self, *args, **opts):
        journal_path = Path(opts['journal']).expanduser().resolve()

        if opts['list_sources']:
            return self._list_sources()
        if opts['rollback']:
            return self._rollback(journal_path, opts['apply'])
        if not opts['from_file']:
            raise CommandError('Укажите --from-file <id StageStudyFile> (или --list-sources).')
        return self._attach(journal_path, opts)

    # ------------------------------------------------------------------ #

    def _list_sources(self):
        qs = (StageStudyFile.objects
              .select_related('annotator', 'stage_study__study')
              .order_by('-pk')[:20])
        for f in qs:
            self.stdout.write(
                f'{f.pk:>6}  {f.annotator.username:<15} '
                f'{f.stage_study.study.title[:50]:<50}  {f.file.name}')

    def _attach(self, journal_path, opts):
        try:
            source = StageStudyFile.objects.select_related('stage_study').get(pk=opts['from_file'])
        except StageStudyFile.DoesNotExist:
            raise CommandError(f'StageStudyFile с id={opts["from_file"]} не найден.')

        if not source.file:
            raise CommandError('У исходной записи нет файла.')
        if not source.file.storage.exists(source.file.name):
            raise CommandError(f'Файл исходной записи отсутствует в хранилище: {source.file.name}')
        if not source.file.name.endswith('.seg.nrrd'):
            self.stdout.write(self.style.WARNING(
                f'Файл «{source.file.name}» не .seg.nrrd: выгрузка с галочкой '
                f'«только .seg.nrrd» его пропустит.'))

        if journal_path.exists() and opts['apply']:
            raise CommandError(
                f'Журнал {journal_path} уже существует — похоже, прошлый тест не откатан. '
                f'Сначала --rollback --apply или укажите другой --journal.')

        tasks = StageStudy.objects.select_related('study', 'stage').order_by('pk')
        if opts['stage'] is not None:
            tasks = tasks.filter(stage_id=opts['stage'])

        annotators = User.objects.filter(role=User.Roles.ANNOTATOR, is_active=True)
        if opts['annotator']:
            annotators = User.objects.filter(username__in=opts['annotator'])
            missing = set(opts['annotator']) - set(annotators.values_list('username', flat=True))
            if missing:
                raise CommandError(f'Не найдены пользователи: {", ".join(sorted(missing))}')
        annotators = list(annotators.order_by('username'))

        if not annotators:
            raise CommandError('Нет ни одного разметчика.')
        tasks = list(tasks)
        if not tasks:
            raise CommandError('Нет ни одной задачи.')

        existing = {
            (f.stage_study_id, f.annotator_id): f
            for f in StageStudyFile.objects.filter(
                stage_study__in=tasks, annotator__in=annotators)
        }

        to_create, to_overwrite, skipped = [], [], 0
        for task in tasks:
            for user in annotators:
                current = existing.get((task.pk, user.pk))
                if current is None:
                    to_create.append((task, user))
                elif current.pk == source.pk:
                    continue
                elif opts['overwrite']:
                    to_overwrite.append(current)
                else:
                    skipped += 1

        self.stdout.write(
            f'Источник: #{source.pk} {source.file.name}\n'
            f'Задач: {len(tasks)}, разметчиков: {len(annotators)} '
            f'({", ".join(u.username for u in annotators)})\n'
            f'Будет создано записей: {len(to_create)}\n'
            f'Будет перезаписано существующих: {len(to_overwrite)}\n'
            f'Пропущено (уже есть своя загрузка): {skipped}')

        if not opts['apply']:
            self.stdout.write(self.style.WARNING('Это план. Для записи добавьте --apply.'))
            return

        journal = {
            'created_at': timezone.now().isoformat(),
            'source_pk': source.pk,
            'source_file': source.file.name,
            'created': [],
            'overwritten': [],
        }

        with transaction.atomic():
            for task, user in to_create:
                obj = StageStudyFile(stage_study=task, annotator=user)
                obj.file.name = source.file.name       # ссылка на тот же файл, без копии
                obj.status = StageStudyFile.FileStatus.UPLOADED
                if hasattr(obj, 'review_comment'):
                    obj.review_comment = TEST_COMMENT
                obj.save()
                journal['created'].append(obj.pk)

            for obj in to_overwrite:
                journal['overwritten'].append({
                    'pk': obj.pk,
                    'file': obj.file.name,
                    'status': obj.status,
                    'review_comment': getattr(obj, 'review_comment', None),
                })
                obj.file.name = source.file.name
                obj.status = StageStudyFile.FileStatus.UPLOADED
                fields = ['file', 'status']
                if hasattr(obj, 'review_comment'):
                    obj.review_comment = TEST_COMMENT
                    fields.append('review_comment')
                obj.save(update_fields=fields)

        journal_path.write_text(json.dumps(journal, ensure_ascii=False, indent=2), encoding='utf-8')
        self.stdout.write(self.style.SUCCESS(
            f'Готово: создано {len(journal["created"])}, '
            f'перезаписано {len(journal["overwritten"])}. Журнал: {journal_path}'))

    def _rollback(self, journal_path, apply):
        if not journal_path.exists():
            raise CommandError(f'Журнал не найден: {journal_path}')
        journal = json.loads(journal_path.read_text(encoding='utf-8'))

        created = StageStudyFile.objects.filter(pk__in=journal['created'],
                                                file=journal['source_file'])
        self.stdout.write(
            f'К удалению: {created.count()} из {len(journal["created"])} созданных записей\n'
            f'К восстановлению: {len(journal["overwritten"])} перезаписанных')

        if not apply:
            self.stdout.write(self.style.WARNING('Это план. Для отката добавьте --apply.'))
            return

        with transaction.atomic():
            # queryset.delete() не вызывает FileField.delete(): общий файл остаётся на месте.
            created.delete()
            for item in journal['overwritten']:
                fields = {'file': item['file'], 'status': item['status']}
                if item.get('review_comment') is not None:
                    fields['review_comment'] = item['review_comment']
                StageStudyFile.objects.filter(pk=item['pk']).update(**fields)

        done_path = journal_path.with_suffix('.rolled_back.json')
        journal_path.rename(done_path)
        self.stdout.write(self.style.SUCCESS(f'Откат выполнен. Журнал перемещён в {done_path}'))
