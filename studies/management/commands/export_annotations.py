"""Management-команда: выгрузка загруженных разметок под анализ пайплайном.

Кладите файл как `studies/management/commands/export_annotations.py`
(не забудьте пустые `__init__.py` в `management/` и `management/commands/`).

Зачем: платформа собирает файлы разметки, а анализ качества делается отдельно,
руками, по локальным путям. Из-за этого обратная связь до разметчика доходит
через дни. Команда закрывает разрыв — выгружает файлы в ту структуру
директорий, которую ждёт пайплайн:

    <выходная директория>/<разметчик>/<пациент>/<файл разметки>

Дальше по этой директории запускается обычная цепочка:

    python 1_file_converter.py          # NRRD_PARENT_DIRPATH = выходная директория
    python 3_analyze_annotations.py     # QC и согласованность разметчиков

Примеры:
    python manage.py export_annotations --output /data/nrrd_from_platform
    python manage.py export_annotations --stage 2 --status UPLOADED --dry-run
    python manage.py export_annotations --output /data/nrrd --annotator ivanov
"""

import re
import shutil
import unicodedata
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from studies.models import StageStudyFile


def normalize_text(text: str) -> str:
    """Приводит текст к тому же виду, что и `functions.normalize_text`.

    Имена директорий должны совпадать с тем, что ждёт пайплайн, иначе
    один и тот же пациент не сойдётся между этапами.

    Аргументы:
        text: Исходная строка.

    Возвращает:
        Нормализованную строку.
    """
    text_normalized = text.lower().strip()
    for char in (' ', '.', '-', "'", '"', '«', '»'):
        text_normalized = text_normalized.replace(char, '_')
    text_normalized = re.sub(r'_+', '_', text_normalized)
    text_normalized = re.sub(r'_?-?\d{8}[Tt]\d{6}[Zz].*', '', text_normalized)
    return unicodedata.normalize('NFC', text_normalized)


class Command(BaseCommand):
    help = 'Выгружает файлы разметки в структуру <разметчик>/<пациент>/ для пайплайна.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--output',
            required=True,
            help='Директория, в которую выгружать файлы.')
        parser.add_argument(
            '--stage',
            type=int,
            default=None,
            help='ID этапа. По умолчанию выгружаются все этапы.')
        parser.add_argument(
            '--status',
            default=None,
            choices=[c for c, _ in StageStudyFile.FileStatus.choices],
            help='Выгружать только файлы с этим статусом.')
        parser.add_argument(
            '--annotator',
            default=None,
            help='Username разметчика. По умолчанию — все.')
        parser.add_argument(
            '--overwrite',
            action='store_true',
            help='Перезаписывать уже выгруженные файлы.')
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Показать, что было бы выгружено, ничего не копируя.')

    def handle(self, *args, **options):
        output_dirpath = Path(options['output']).expanduser().resolve()

        queryset = (
            StageStudyFile.objects
            .select_related('annotator', 'stage_study__study', 'stage_study__stage')
            .order_by('stage_study__stage__order', 'annotator__username'))

        if options['stage'] is not None:
            queryset = queryset.filter(stage_study__stage_id=options['stage'])
        if options['status']:
            queryset = queryset.filter(status=options['status'])
        if options['annotator']:
            queryset = queryset.filter(annotator__username=options['annotator'])

        total = queryset.count()
        if not total:
            raise CommandError('По заданным фильтрам не найдено ни одного файла разметки.')

        self.stdout.write(f'Файлов к выгрузке: {total}')
        if options['dry_run']:
            self.stdout.write(self.style.WARNING('Режим --dry-run: ничего не копируется.'))

        exported = 0
        skipped = 0
        failed = 0

        for study_file in queryset.iterator():
            marker_id = study_file.annotator.username
            patient_id = normalize_text(study_file.stage_study.study.title)

            if not study_file.file:
                self.stderr.write(f'  пропуск: у записи {study_file.pk} нет файла')
                skipped += 1
                continue

            source_path = Path(study_file.file.path)
            if not source_path.is_file():
                # Запись в БД есть, а файла на диске нет — это стоит увидеть.
                self.stderr.write(self.style.ERROR(
                    f'  нет файла на диске: {source_path}'))
                failed += 1
                continue

            target_dirpath = output_dirpath / marker_id / patient_id
            target_path = target_dirpath / source_path.name

            if target_path.exists() and not options['overwrite']:
                skipped += 1
                continue

            self.stdout.write(f'  {marker_id} / {patient_id} / {source_path.name}')

            if options['dry_run']:
                exported += 1
                continue

            try:
                target_dirpath.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_path, target_path)
            except OSError as error:
                self.stderr.write(self.style.ERROR(f'  ошибка копирования: {error}'))
                failed += 1
                continue

            exported += 1

        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(
            f'Выгружено: {exported}, пропущено: {skipped}, с ошибками: {failed}'))
        self.stdout.write(f'Директория: {output_dirpath}')
        self.stdout.write(
            'Дальше: 1_file_converter.py (NRRD_PARENT_DIRPATH = эта директория), '
            'затем 3_analyze_annotations.py')

        if failed:
            raise CommandError(f'{failed} файл(ов) выгрузить не удалось.')
