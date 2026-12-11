"""Массовая выгрузка разметок вместе с соответствующими снимками.

Модуль отвечает только за сбор и упаковку данных — без HTTP и без форм,
чтобы одну и ту же логику могли использовать и веб-страница выгрузки
(`studies/views_export.py`), и management-команда `export_annotations`.

Главное правило выгрузки: в архив попадают только полные пары
«файл разметки + файл снимка». Если у записи нет файла разметки, файл
потерян на диске, это не `.seg.nrrd` или у снимка нет исходного файла —
пара считается неполной, в архив не идёт и попадает в список пропущенных
с указанием причины. Так выгрузка не создаёт молчаливых дыр, из-за которых
пайплайн потом печатает `!!! No NII.GZ for ... !!!` и идёт дальше.

Структура архива задаётся раскладкой:

    LAYOUT_PAIRED (по умолчанию)
        <разметчик>/<пациент>/<файл разметки>
        <разметчик>/<пациент>/<файл снимка>

    LAYOUT_PIPELINE
        nrrd/<разметчик>/<пациент>/<файл разметки>
        dicom/<пациент>/<файл снимка>

Первая раскладка удобна человеку: разметка и снимок лежат рядом.
Вторая повторяет то, что ждут `NRRD_PARENT_DIRPATH` и `DICOM_PARENT_DIRPATH`
в `constants.py` пайплайна, и не дублирует снимок для каждого разметчика.

Имена директорий пациентов нормализуются той же функцией, что и в пайплайне
(`functions.normalize_text`), иначе один и тот же пациент не сойдётся
между этапами.
"""

from __future__ import annotations

import csv
import io
import re
import time
import unicodedata
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import IO, Iterable, Iterator

from django.conf import settings
from django.db.models import QuerySet
from django.utils import timezone

from .models import StageStudyFile

# Расширение файла разметки, который ждёт пайплайн.
SEG_NRRD_SUFFIX = '.seg.nrrd'

# Составные расширения, которые нельзя резать по последней точке.
COMPOUND_SUFFIXES = (SEG_NRRD_SUFFIX, '.nii.gz', '.nrrd.gz', '.tar.gz')

# Имена файлов внутри архива. Django хранит загруженное под своим именем
# и при совпадении дописывает случайный хвост (`Segmentation_vN9G5fd.seg.nrrd`).
# Тащить этот хвост в выгрузку незачем: пациент и разметчик уже заданы
# директориями, а пайплайн ищет файл по расширению. Исходные пути
# сохраняются в manifest.csv.
ANNOTATION_STEM = 'Segmentation'
IMAGE_STEM = 'image'

# Размер буфера при перекладывании файла в архив.
COPY_BUFFER_SIZE = 1024 * 1024

# Раскладки директорий внутри архива.
LAYOUT_PAIRED = 'paired'
LAYOUT_PIPELINE = 'pipeline'

LAYOUT_CHOICES = (
    (LAYOUT_PAIRED, 'Разметка и снимок рядом: <разметчик>/<пациент>/'),
    (LAYOUT_PIPELINE, 'Под пайплайн: nrrd/<разметчик>/<пациент>/ и dicom/<пациент>/'),
)

# Лимита на размер выгрузки нет: архив не собирается на диске сервера,
# а отдаётся потоком прямо в ответ (см. `iter_zip`). Сервер держит
# в памяти только текущий кусок файла, поэтому размер выгрузки ограничен
# лишь местом на диске у того, кто скачивает.


class SkipReason:
    """Причины, по которым пара не попала в выгрузку."""

    NO_ANNOTATION = 'no_annotation'
    ANNOTATION_MISSING = 'annotation_missing'
    NOT_SEG_NRRD = 'not_seg_nrrd'
    NO_IMAGE = 'no_image'
    IMAGE_MISSING = 'image_missing'


SKIP_REASON_LABELS = {
    SkipReason.NO_ANNOTATION: 'Файл разметки не прикреплён к записи',
    SkipReason.ANNOTATION_MISSING: 'Файл разметки не найден в хранилище',
    SkipReason.NOT_SEG_NRRD: f'Файл разметки не в формате {SEG_NRRD_SUFFIX}',
    SkipReason.NO_IMAGE: 'У снимка не загружен исходный файл',
    SkipReason.IMAGE_MISSING: 'Файл снимка не найден в хранилище',
}


def normalize_text(text: str) -> str:
    """Приводит текст к тому же виду, что и `functions.normalize_text`.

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


def sanitize_path_part(name: str) -> str:
    """Убирает из имени всё, чем можно выйти за пределы архива.

    Имена директорий собираются из данных БД (логин разметчика, название
    снимка), а они приходят от пользователей. `..` или `/` в названии
    снимка превратили бы архив в zip-slip.

    Аргументы:
        name: Кандидат в имя директории или файла.

    Возвращает:
        Безопасный фрагмент пути; никогда не пустую строку.
    """
    cleaned = name.replace('\\', '/').split('/')[-1]
    cleaned = cleaned.replace('\x00', '').strip().strip('.')
    cleaned = re.sub(r'[:*?"<>|]', '_', cleaned)
    return cleaned or 'unnamed'


def file_suffix(name: str) -> str:
    """Возвращает расширение файла, не разрезая составные вроде `.seg.nrrd`.

    Аргументы:
        name: Имя или путь файла.

    Возвращает:
        Расширение вместе с точкой либо пустую строку.
    """
    lowered = name.lower()
    for suffix in COMPOUND_SUFFIXES:
        if lowered.endswith(suffix):
            return name[-len(suffix):]
    _, dot, tail = name.rpartition('.')
    return f'{dot}{tail}' if dot and '/' not in tail else ''


def archive_basename(name: str, stem: str) -> str:
    """Имя файла внутри архива: понятный stem плюс исходное расширение."""
    return f'{stem}{file_suffix(name)}'


@dataclass(frozen=True)
class ExportFilters:
    """Набор фильтров выгрузки."""

    date_from: date | None = None
    date_to: date | None = None
    stage_id: int | None = None
    annotator_id: int | None = None
    statuses: tuple[str, ...] = ()
    seg_nrrd_only: bool = True

    def describe(self) -> str:
        """Короткое описание фильтров для интерфейса и логов."""
        parts = []
        if self.date_from or self.date_to:
            start = self.date_from.strftime('%d.%m.%Y') if self.date_from else '…'
            end = self.date_to.strftime('%d.%m.%Y') if self.date_to else '…'
            parts.append(f'период {start} — {end}')
        if self.statuses:
            labels = dict(StageStudyFile.FileStatus.choices)
            parts.append(', '.join(labels.get(s, s) for s in self.statuses))
        if self.seg_nrrd_only:
            parts.append(f'только {SEG_NRRD_SUFFIX}')
        return '; '.join(parts) if parts else 'без фильтров'


@dataclass
class ExportItem:
    """Полная пара «разметка + снимок», готовая к упаковке."""

    file_id: int
    annotator: str
    patient: str
    study_title: str
    stage: str
    status: str
    uploaded_at: datetime
    annotation_file: object          # FieldFile с разметкой
    image_file: object               # FieldFile со снимком
    annotation_size: int
    image_size: int
    annotation_arcname: str = ''
    image_arcname: str = ''

    @property
    def total_size(self) -> int:
        return self.annotation_size + self.image_size


@dataclass
class SkippedItem:
    """Запись, не попавшая в выгрузку, и причина."""

    file_id: int
    annotator: str
    patient: str
    stage: str
    uploaded_at: datetime | None
    reason: str

    @property
    def reason_label(self) -> str:
        return SKIP_REASON_LABELS.get(self.reason, self.reason)


@dataclass
class ExportPlan:
    """Что именно будет выгружено и что осталось за бортом."""

    filters: ExportFilters
    items: list[ExportItem] = field(default_factory=list)
    skipped: list[SkippedItem] = field(default_factory=list)

    @property
    def pairs_count(self) -> int:
        return len(self.items)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)

    @property
    def patients_count(self) -> int:
        return len({(item.annotator, item.patient) for item in self.items})

    @property
    def total_bytes(self) -> int:
        """Суммарный размер файлов без учёта дублей снимков.

        В раскладке `paired` один и тот же снимок кладётся в директорию
        каждого разметчика, так что реальный архив может быть больше.
        Для проверки лимита считаем по факту раскладки — см. `archive_bytes`.
        """
        return sum(item.total_size for item in self.items)

    def archive_bytes(self, layout: str = LAYOUT_PAIRED, *, with_images: bool = True) -> int:
        """Оценка размера архива для заданной раскладки.

        Снимки весят на порядки больше разметки (сотни мегабайт против
        килобайт), поэтому без них архив почти ничего не весит.
        """
        total = sum(item.annotation_size for item in self.items)
        if not with_images:
            return total
        seen: set[tuple[str, ...]] = set()
        for item in self.items:
            key = (
                (item.annotator, item.patient) if layout == LAYOUT_PAIRED
                else (item.patient,))
            if key in seen:
                continue
            seen.add(key)
            total += item.image_size
        return total


def _day_bounds(day: date, *, end: bool = False) -> datetime:
    """Границы суток с учётом текущего часового пояса.

    Аргументы:
        day: Дата.
        end: Если True, возвращается начало следующих суток.

    Возвращает:
        Момент времени, пригодный для сравнения с `uploaded_at`.
    """
    moment = datetime.combine(day + timedelta(days=1) if end else day, datetime.min.time())
    if settings.USE_TZ:
        return timezone.make_aware(moment, timezone.get_current_timezone())
    return moment


def build_queryset(filters: ExportFilters) -> QuerySet:
    """Собирает queryset файлов разметки по фильтрам.

    Аргументы:
        filters: Фильтры выгрузки.

    Возвращает:
        QuerySet `StageStudyFile` с подтянутыми связями.
    """
    queryset = (
        StageStudyFile.objects
        .select_related('annotator', 'stage_study__study', 'stage_study__stage')
        .order_by('annotator__username', 'stage_study__study__title', 'uploaded_at'))

    if filters.date_from:
        queryset = queryset.filter(uploaded_at__gte=_day_bounds(filters.date_from))
    if filters.date_to:
        # Верхняя граница — включительно по дате, поэтому сравниваем
        # с началом следующих суток, а не с 23:59:59.
        queryset = queryset.filter(uploaded_at__lt=_day_bounds(filters.date_to, end=True))
    if filters.stage_id:
        queryset = queryset.filter(stage_study__stage_id=filters.stage_id)
    if filters.annotator_id:
        queryset = queryset.filter(annotator_id=filters.annotator_id)
    if filters.statuses:
        queryset = queryset.filter(status__in=list(filters.statuses))

    return queryset


def _file_size(fieldfile) -> int | None:
    """Размер файла в хранилище или None, если файла нет.

    Хранилище может быть каким угодно (локальное, S3), поэтому идём
    через API storage, а не через `file.path`, который есть не везде.
    """
    if not fieldfile or not fieldfile.name:
        return None
    try:
        if not fieldfile.storage.exists(fieldfile.name):
            return None
        return fieldfile.storage.size(fieldfile.name)
    except (OSError, NotImplementedError, ValueError):
        return None


def _is_seg_nrrd(name: str) -> bool:
    return name.lower().endswith(SEG_NRRD_SUFFIX)


def collect(filters: ExportFilters) -> ExportPlan:
    """Формирует план выгрузки: полные пары и список пропущенных.

    Аргументы:
        filters: Фильтры выгрузки.

    Возвращает:
        `ExportPlan` с парами и причинами пропуска.
    """
    plan = ExportPlan(filters=filters)

    for study_file in build_queryset(filters).iterator():
        study = study_file.stage_study.study
        annotator = sanitize_path_part(study_file.annotator.username)
        patient = sanitize_path_part(normalize_text(study.title))
        stage_name = str(study_file.stage_study.stage)

        def skip(reason: str) -> None:
            plan.skipped.append(SkippedItem(
                file_id=study_file.pk,
                annotator=annotator,
                patient=patient,
                stage=stage_name,
                uploaded_at=study_file.uploaded_at,
                reason=reason))

        if not study_file.file or not study_file.file.name:
            skip(SkipReason.NO_ANNOTATION)
            continue

        if filters.seg_nrrd_only and not _is_seg_nrrd(study_file.file.name):
            skip(SkipReason.NOT_SEG_NRRD)
            continue

        annotation_size = _file_size(study_file.file)
        if annotation_size is None:
            skip(SkipReason.ANNOTATION_MISSING)
            continue

        if not study.source_file or not study.source_file.name:
            skip(SkipReason.NO_IMAGE)
            continue

        image_size = _file_size(study.source_file)
        if image_size is None:
            skip(SkipReason.IMAGE_MISSING)
            continue

        plan.items.append(ExportItem(
            file_id=study_file.pk,
            annotator=annotator,
            patient=patient,
            study_title=study.title,
            stage=stage_name,
            status=study_file.get_status_display(),
            uploaded_at=study_file.uploaded_at,
            annotation_file=study_file.file,
            image_file=study.source_file,
            annotation_size=annotation_size,
            image_size=image_size))

    return plan


def assign_arcnames(plan: ExportPlan, layout: str = LAYOUT_PAIRED) -> None:
    """Проставляет путям внутри архива окончательные имена.

    Аргументы:
        plan: План выгрузки.
        layout: Раскладка директорий (`LAYOUT_PAIRED` или `LAYOUT_PIPELINE`).
    """
    used: set[str] = set()

    def unique(path: str) -> str:
        """Разводит совпадающие имена суффиксом _2, _3, …"""
        if path not in used:
            used.add(path)
            return path
        head, _, tail = path.rpartition('/')
        stem, dot, suffix = tail.partition('.')
        counter = 2
        while True:
            candidate = f'{head}/{stem}_{counter}{dot}{suffix}' if head else f'{stem}_{counter}{dot}{suffix}'
            if candidate not in used:
                used.add(candidate)
                return candidate
            counter += 1

    for item in plan.items:
        annotation_name = sanitize_path_part(
            archive_basename(item.annotation_file.name, ANNOTATION_STEM))
        image_name = sanitize_path_part(
            archive_basename(item.image_file.name, IMAGE_STEM))

        if layout == LAYOUT_PIPELINE:
            item.annotation_arcname = unique(
                f'nrrd/{item.annotator}/{item.patient}/{annotation_name}')
            # Снимок один на пациента: в этой раскладке он не дублируется
            # по разметчикам, поэтому имя не разводим — пусть совпадёт.
            item.image_arcname = f'dicom/{item.patient}/{image_name}'
        else:
            base = f'{item.annotator}/{item.patient}'
            item.annotation_arcname = unique(f'{base}/{annotation_name}')
            item.image_arcname = unique(f'{base}/{image_name}')


def _manifest_csv(plan: ExportPlan) -> bytes:
    """CSV-манифест выгруженных пар."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=';')
    writer.writerow([
        'Пациент', 'Название снимка', 'Разметчик', 'Этап', 'Статус',
        'Дата загрузки', 'Файл разметки', 'Файл снимка',
        'Размер разметки, байт', 'Размер снимка, байт',
        'Разметка в хранилище', 'Снимок в хранилище'])
    for item in plan.items:
        writer.writerow([
            item.patient,
            item.study_title,
            item.annotator,
            item.stage,
            item.status,
            timezone.localtime(item.uploaded_at).strftime('%d.%m.%Y %H:%M')
            if settings.USE_TZ else item.uploaded_at.strftime('%d.%m.%Y %H:%M'),
            item.annotation_arcname,
            item.image_arcname,
            item.annotation_size,
            item.image_size,
            item.annotation_file.name,
            item.image_file.name])
    return buffer.getvalue().encode('utf-8-sig')


def _skipped_csv(plan: ExportPlan) -> bytes:
    """CSV со списком того, что в выгрузку не попало."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=';')
    writer.writerow(['Пациент', 'Разметчик', 'Этап', 'Дата загрузки', 'Причина'])
    for skipped in plan.skipped:
        writer.writerow([
            skipped.patient,
            skipped.annotator,
            skipped.stage,
            timezone.localtime(skipped.uploaded_at).strftime('%d.%m.%Y %H:%M')
            if skipped.uploaded_at and settings.USE_TZ
            else (skipped.uploaded_at.strftime('%d.%m.%Y %H:%M') if skipped.uploaded_at else ''),
            skipped.reason_label])
    return buffer.getvalue().encode('utf-8-sig')


class _ChunkSink:
    """Файловый объект «только на запись», копящий байты до выдачи наружу.

    `zipfile` пишет в него, а генератор `iter_zip` забирает накопленное
    после каждого куска. Метода `seek` нет намеренно: `zipfile` видит
    поток без перемотки и пишет размеры и CRC в дескриптор данных после
    файла, а не возвращается к заголовку. Так архив можно отдавать
    клиенту по мере сборки, не храня его целиком ни на диске, ни в памяти.
    """

    def __init__(self) -> None:
        self._chunks: list[bytes] = []

    def write(self, data) -> int:
        if data:
            self._chunks.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def drain(self) -> Iterator[bytes]:
        """Отдаёт накопленное и очищает буфер."""
        chunks, self._chunks = self._chunks, []
        yield from chunks


def iter_zip(
        plan: ExportPlan,
        *,
        layout: str = LAYOUT_PAIRED,
        with_manifest: bool = False,
        with_images: bool = True) -> Iterator[bytes]:
    """Собирает архив выгрузки и отдаёт его кусками по мере сборки.

    Файлы кладутся без сжатия: `.seg.nrrd` и `.nii.gz` уже сжаты, а на
    гигабайтах снимков deflate только жжёт процессор. Временного файла
    нет, поэтому размер выгрузки не упирается в свободное место на сервере.

    Аргументы:
        plan: План выгрузки.
        layout: Раскладка директорий внутри архива.
        with_manifest: Класть ли в архив manifest.csv и skipped.csv.
        with_images: Класть ли в архив снимки. Без них уходит только
            разметка, а пути к снимкам остаются в manifest.csv.

    Возвращает:
        Итератор кусков ZIP-архива; их конкатенация — готовый архив.
    """
    assign_arcnames(plan, layout)
    written_images: set[str] = set()
    sink = _ChunkSink()

    with zipfile.ZipFile(sink, 'w', zipfile.ZIP_STORED, allowZip64=True) as archive:
        for item in plan.items:
            yield from _stream_into_archive(
                archive, sink, item.annotation_file, item.annotation_arcname,
                item.annotation_size)
            if not with_images or item.image_arcname in written_images:
                continue
            written_images.add(item.image_arcname)
            yield from _stream_into_archive(
                archive, sink, item.image_file, item.image_arcname, item.image_size)

        if with_manifest:
            archive.writestr('manifest.csv', _manifest_csv(plan))
            if plan.skipped:
                archive.writestr('skipped.csv', _skipped_csv(plan))
            yield from sink.drain()

    # Центральный каталог дописывается при закрытии архива.
    yield from sink.drain()


def write_zip(
        plan: ExportPlan,
        target: IO[bytes],
        *,
        layout: str = LAYOUT_PAIRED,
        with_manifest: bool = False,
        with_images: bool = True) -> None:
    """Пишет архив выгрузки в открытый бинарный файловый объект.

    Обёртка над `iter_zip` для management-команд и тестов: тот же архив,
    байт в байт, что уходит пользователю со страницы выгрузки.
    """
    for chunk in iter_zip(
            plan, layout=layout, with_manifest=with_manifest, with_images=with_images):
        target.write(chunk)


def _stream_into_archive(
        archive: zipfile.ZipFile,
        sink: _ChunkSink,
        fieldfile,
        arcname: str,
        size: int) -> Iterator[bytes]:
    """Перекладывает файл из хранилища в архив, отдавая куски по ходу.

    Размер файла известен заранее из плана; по нему `zipfile` решает,
    нужен ли формат ZIP64. Без этого файл больше 4 ГБ упал бы на записи:
    в потоке без перемотки заголовок не переписать задним числом.
    """
    info = zipfile.ZipInfo(arcname, date_time=time.localtime()[:6])
    info.compress_type = zipfile.ZIP_STORED
    info.file_size = size
    with (fieldfile.storage.open(fieldfile.name, 'rb') as source,
          archive.open(info, 'w') as destination):
        while chunk := source.read(COPY_BUFFER_SIZE):
            destination.write(chunk)
            yield from sink.drain()
    yield from sink.drain()


def archive_filename(filters: ExportFilters) -> str:
    """Имя ZIP-файла с периодом выгрузки."""
    if filters.date_from or filters.date_to:
        start = filters.date_from.strftime('%Y%m%d') if filters.date_from else 'all'
        end = filters.date_to.strftime('%Y%m%d') if filters.date_to else 'all'
        period = f'{start}-{end}'
    else:
        period = 'all'
    stamp = timezone.localtime().strftime('%Y%m%d-%H%M') if settings.USE_TZ \
        else datetime.now().strftime('%Y%m%d-%H%M')
    return f'annotations_{period}_{stamp}.zip'


def humanize_bytes(size: int | float) -> str:
    """Размер в читаемом виде: 1.4 ГБ вместо 1503238553."""
    units: Iterable[str] = ('Б', 'КБ', 'МБ', 'ГБ', 'ТБ')
    value = float(size)
    for unit in units:
        if value < 1024 or unit == 'ТБ':
            return f'{value:.0f} {unit}' if unit == 'Б' else f'{value:.1f} {unit}'
        value /= 1024
    return f'{value:.1f} ТБ'