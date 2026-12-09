"""Management-команда: удаляет загруженные файлы разметки выбранных этапов.

Кладите файл как `studies/management/commands/delete_annotation_files.py`.

Удаляются записи `StageStudyFile` (файл разметки разметчика по задаче)
и сами файлы из хранилища. Снимки (`Study`), задачи (`StageStudy`),
отметки экспертов в матрицах и итоговые матрицы НЕ трогаются.

Без `--confirm` команда только показывает, что будет удалено:

    python manage.py delete_annotation_files --stage 1 --stage 2 --stage 3 --stage 4

Удаление:

    python manage.py delete_annotation_files --stage 1 --stage 2 --stage 3 --stage 4 --confirm

Перед удалением на сервере сделайте резервную копию базы и медиа.
"""

from collections import Counter

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from studies.models import Stage, StageStudy, StageStudyFile, StageStudyStatus


class Command(BaseCommand):
    help = 'Удаляет загруженные файлы разметки выбранных этапов (по умолчанию — только показывает).'

    def add_arguments(self, parser):
        parser.add_argument('--stage', type=int, action='append', required=True,
                            help='ID этапа (можно несколько раз).')
        parser.add_argument('--annotator', action='append', default=None,
                            help='Только файлы этого разметчика (username, можно несколько раз).')
        parser.add_argument('--reset-status', action='store_true',
                            help='Вернуть задачам этих этапов статус «Новое».')
        parser.add_argument('--confirm', action='store_true',
                            help='Действительно удалить. Без флага — только отчёт.')

    def handle(self, *args, **opts):
        stage_ids = sorted(set(opts['stage']))
        stages = list(Stage.objects.filter(pk__in=stage_ids).order_by('pk'))
        missing = set(stage_ids) - {s.pk for s in stages}
        if missing:
            raise CommandError(f'Нет этапов с ID: {sorted(missing)}')

        files = StageStudyFile.objects.filter(stage_study__stage__in=stages)
        if opts['annotator']:
            files = files.filter(annotator__username__in=opts['annotator'])
        files = list(files.select_related('stage_study', 'annotator'))

        total_bytes, missing_on_disk = 0, 0
        unique_names = {f.file.name for f in files}
        for f in {f.file.name: f for f in files}.values():
            try:
                total_bytes += f.file.size
            except (FileNotFoundError, OSError, ValueError):
                missing_on_disk += 1

        by_stage = Counter(f.stage_study.stage_id for f in files)
        by_status = Counter(f.status for f in files)

        mode = 'УДАЛЕНИЕ' if opts['confirm'] else 'Проверка (ничего не удалено)'
        self.stdout.write(self.style.MIGRATE_HEADING(mode))
        for stage in stages:
            self.stdout.write(f'  {stage.pk}: {stage.name} — файлов: {by_stage[stage.pk]}')
        self.stdout.write(
            f'Всего записей: {len(files)}, разных файлов: {len(unique_names)}, '
            f'{total_bytes / 1024 ** 2:.1f} МБ на диске; '
            f'статусы: {dict(by_status)}')
        if missing_on_disk:
            self.stdout.write(self.style.WARNING(
                f'Записей без файла на диске: {missing_on_disk} (будут удалены только записи).'))

        tasks = StageStudy.objects.filter(stage__in=stages)
        if opts['reset_status']:
            changed = tasks.exclude(status=StageStudyStatus.NEW).count()
            self.stdout.write(f'Задач, которым вернётся статус «Новое»: {changed}')

        if not opts['confirm']:
            self.stdout.write('Для удаления повторите команду с --confirm.')
            return

        storages = {f.file.name: f.file.storage for f in files if f.file.name}
        with transaction.atomic():
            deleted, _ = StageStudyFile.objects.filter(pk__in=[f.pk for f in files]).delete()
            if opts['reset_status']:
                tasks.update(status=StageStudyStatus.NEW)
            # Один файл на диске может быть привязан к нескольким записям
            # (например, после массовой загрузки одного и того же файла).
            # Файлы, на которые ещё ссылаются оставшиеся записи, не трогаем.
            still_used = set(StageStudyFile.objects.filter(
                file__in=list(storages)).values_list('file', flat=True))

        # Файлы с диска — только после успешного коммита: если база откатится,
        # ссылки на файлы останутся целыми.
        disk_deleted, disk_errors = 0, 0
        for name, storage in storages.items():
            if name in still_used:
                continue
            try:
                storage.delete(name)
                disk_deleted += 1
            except OSError:
                disk_errors += 1

        self.stdout.write(self.style.SUCCESS(
            f'Удалено записей: {deleted}, файлов с диска: {disk_deleted}'))
        if still_used:
            self.stdout.write(f'Оставлено на диске (используются другими записями): {len(still_used)}')
        if disk_errors:
            self.stdout.write(self.style.WARNING(f'Не удалось удалить с диска: {disk_errors}'))