"""Страница массовой выгрузки разметок со снимками.

Отдельный модуль, чтобы не разрастался `studies/views.py`: здесь только
форма фильтров и две view — предпросмотр и скачивание архива. Вся логика
сборки живёт в `studies/exports.py`.

Доступ — эксперт и администратор: в архиве лежат ФИО пациентов
в именах директорий, разметчику это видеть незачем.
"""

from __future__ import annotations

import tempfile
from datetime import timedelta

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.http import FileResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_POST

from users.models import User
from users.permissions import role_required

from . import exports
from .exports import ExportFilters
from .models import Stage, StageStudyFile

# Сколько строк показывать в таблице предпросмотра.
# Счётчики при этом считаются по всей выборке.
PREVIEW_LIMIT = 300

# Период по умолчанию при первом открытии страницы.
DEFAULT_PERIOD_DAYS = 30


class ExportFilterForm(forms.Form):
    """Фильтры массовой выгрузки."""

    date_from = forms.DateField(
        label='Дата с',
        required=False,
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-input'}))

    date_to = forms.DateField(
        label='Дата по',
        required=False,
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-input'}))

    stage = forms.ModelChoiceField(
        label='Этап',
        queryset=Stage.objects.all(),
        required=False,
        empty_label='Все этапы',
        widget=forms.Select(attrs={'class': 'form-input'}))

    annotator = forms.ModelChoiceField(
        label='Разметчик',
        queryset=get_user_model().objects.none(),
        required=False,
        empty_label='Все разметчики',
        widget=forms.Select(attrs={'class': 'form-input'}))

    statuses = forms.MultipleChoiceField(
        label='Статус файла',
        choices=StageStudyFile.FileStatus.choices,
        required=False,
        widget=forms.CheckboxSelectMultiple)

    seg_nrrd_only = forms.BooleanField(
        label=f'Только файлы {exports.SEG_NRRD_SUFFIX}',
        required=False,
        initial=True)

    layout = forms.ChoiceField(
        label='Структура архива',
        choices=exports.LAYOUT_CHOICES,
        required=False,
        initial=exports.LAYOUT_PAIRED,
        widget=forms.Select(attrs={'class': 'form-input'}))

    with_manifest = forms.BooleanField(
        label='Положить в архив manifest.csv',
        required=False,
        initial=True)

    # Галочка «выключает» снимки, а не «включает»: отсутствие поля в запросе
    # значит прежнее поведение — пары «разметка + снимок».
    annotations_only = forms.BooleanField(
        label='Только разметка, без снимков',
        required=False,
        initial=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Список разметчиков строим здесь, а не в объявлении поля:
        # queryset на уровне класса вычислился бы один раз при импорте.
        self.fields['annotator'].queryset = (
            get_user_model().objects
            .filter(stage_study_files__isnull=False)
            .distinct()
            .order_by('username'))

    def clean(self):
        cleaned = super().clean()
        date_from = cleaned.get('date_from')
        date_to = cleaned.get('date_to')
        if date_from and date_to and date_from > date_to:
            raise forms.ValidationError(
                'Начало периода позже его конца — проверьте даты.')
        return cleaned

    def to_filters(self) -> ExportFilters:
        """Превращает валидные данные формы в фильтры выгрузки."""
        stage = self.cleaned_data.get('stage')
        annotator = self.cleaned_data.get('annotator')
        return ExportFilters(
            date_from=self.cleaned_data.get('date_from'),
            date_to=self.cleaned_data.get('date_to'),
            stage_id=stage.pk if stage else None,
            annotator_id=annotator.pk if annotator else None,
            statuses=tuple(self.cleaned_data.get('statuses') or ()),
            seg_nrrd_only=bool(self.cleaned_data.get('seg_nrrd_only')))

    @property
    def selected_layout(self) -> str:
        """Раскладка архива. Имя отличается от имени поля намеренно:
        `form.layout` в шаблоне — это BoundField, а не эта строка."""
        return self.cleaned_data.get('layout') or exports.LAYOUT_PAIRED

    @property
    def wants_manifest(self) -> bool:
        return bool(self.cleaned_data.get('with_manifest'))

    @property
    def wants_images(self) -> bool:
        return not self.cleaned_data.get('annotations_only')


def _default_initial() -> dict:
    """Значения формы при первом открытии страницы: последний месяц."""
    today = timezone.localdate()
    return {
        'date_from': today - timedelta(days=DEFAULT_PERIOD_DAYS),
        'date_to': today,
        'seg_nrrd_only': True,
        'with_manifest': True,
        'layout': exports.LAYOUT_PAIRED,
    }


def _page_context(form: ExportFilterForm, plan=None, *, error: str = '') -> dict:
    """Общий контекст страницы для предпросмотра и для ошибок скачивания."""
    context = {
        'form': form,
        'plan': plan,
        'error': error,
        'preview_limit': PREVIEW_LIMIT,
        'max_size_human': exports.humanize_bytes(exports.max_export_bytes()),
    }
    if plan is not None:
        if form.is_bound and form.is_valid():
            layout, with_images = form.selected_layout, form.wants_images
        else:
            layout, with_images = exports.LAYOUT_PAIRED, True
        archive_bytes = plan.archive_bytes(layout, with_images=with_images)
        context.update({
            'items': plan.items[:PREVIEW_LIMIT],
            'skipped': plan.skipped[:PREVIEW_LIMIT],
            'archive_size_human': exports.humanize_bytes(archive_bytes),
            'too_big': archive_bytes > exports.max_export_bytes(),
        })
    return context


@login_required
@role_required(User.Roles.EXPERT, User.Roles.ADMIN)
def export_page(request):
    """Показывает фильтры и предпросмотр: что уйдёт в архив, а что нет."""
    if request.GET:
        form = ExportFilterForm(request.GET)
    else:
        form = ExportFilterForm(initial=_default_initial())

    plan = None
    if form.is_bound and form.is_valid():
        plan = exports.collect(form.to_filters())
    elif not form.is_bound:
        # Первое открытие: сразу показываем последний месяц,
        # чтобы страница не выглядела пустой.
        preview_form = ExportFilterForm(
            {key: value for key, value in _default_initial().items()})
        if preview_form.is_valid():
            plan = exports.collect(preview_form.to_filters())

    return render(request, 'studies/export.html', _page_context(form, plan))


@login_required
@role_required(User.Roles.EXPERT, User.Roles.ADMIN)
@require_POST
def export_download(request):
    """Собирает ZIP по фильтрам и отдаёт его на скачивание."""
    form = ExportFilterForm(request.POST)

    if not form.is_valid():
        return render(request, 'studies/export.html', _page_context(form))

    filters = form.to_filters()
    plan = exports.collect(filters)

    if not plan.items:
        return render(request, 'studies/export.html', _page_context(
            form, plan,
            error='По этим фильтрам нет ни одной полной пары «разметка + снимок».'))

    archive_bytes = plan.archive_bytes(
        form.selected_layout, with_images=form.wants_images)
    if archive_bytes > exports.max_export_bytes():
        return render(request, 'studies/export.html', _page_context(
            form, plan,
            error=(
                f'Выгрузка весит {exports.humanize_bytes(archive_bytes)} — '
                f'больше лимита {exports.humanize_bytes(exports.max_export_bytes())}. '
                f'Сузьте период или выберите одного разметчика.')))

    # Пишем во временный файл: он удаляется сам, как только Django
    # закроет ответ, и не занимает память на гигабайтных снимках.
    archive = tempfile.TemporaryFile()
    exports.write_zip(
        plan, archive,
        layout=form.selected_layout,
        with_manifest=form.wants_manifest,
        with_images=form.wants_images)
    size = archive.tell()
    archive.seek(0)

    response = FileResponse(
        archive,
        as_attachment=True,
        filename=exports.archive_filename(filters),
        content_type='application/zip')
    response['Content-Length'] = size
    return response