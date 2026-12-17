"""Теги для навигации и значков статусов.

Подключение в шаблоне: `{% load workspace_tags %}`.
"""

from django import template
from django.utils.html import format_html

from workspace import access

register = template.Library()

# Статус задачи (StageStudy.status) → (css-модификатор, подпись).
TASK_STATUS = {
    'NEW': ('new', 'Новое'),
    'IN_PROGRESS': ('progress', 'В работе'),
    'UNDER_REVIEW': ('review', 'На проверке'),
    'APPROVED': ('done', 'Принято'),
    'REJECTED': ('rejected', 'Отклонено'),
}

# Статус файла разметки (StageStudyFile.status).
FILE_STATUS = {
    'UPLOADED': ('review', 'Ждёт проверки'),
    'ACCEPTED': ('done', 'Принят'),
    'REJECTED': ('rejected', 'Отклонён'),
}

# Разделы меню → имена маршрутов, при которых пункт подсвечен.
# Имена из studies/dashboard зашиты здесь, а не в шаблонах, чтобы
# подсветка не зависела от того, переопределил ли шаблон блок nav_*.
SECTIONS = {
    'home': {'home', 'profile', 'password_change', 'password_change_done'},
    'studies': {
        'stage_list', 'study_list', 'study_detail', 'matrix', 'matrix_final',
        'mark_history',
    },
    'review': {'review_queue'},
    'dashboard': {'stage_dashboard'},
    'consistency': {'consistency_report'},
}
SECTION_PREFIXES = {
    'manage': 'manage_',
    'export': 'export_',
}


def _badge(mapping, value):
    css, label = mapping.get(value, ('new', value or '—'))
    return format_html('<span class="badge badge-{}">{}</span>', css, label)


@register.simple_tag
def task_badge(status):
    """Значок статуса задачи: `{% task_badge ss.status %}`."""
    return _badge(TASK_STATUS, status)


@register.simple_tag
def file_badge(status):
    """Значок статуса файла разметки: `{% file_badge f.status %}`."""
    return _badge(FILE_STATUS, status)


@register.filter
def task_status_label(status):
    return TASK_STATUS.get(status, ('', status))[1]


@register.filter
def can_manage(user):
    return access.is_manager(user)


@register.filter
def can_review(user):
    return access.is_reviewer(user)


@register.filter
def is_annotator(user):
    return access.is_annotator(user)


@register.simple_tag(takes_context=True)
def nav_active(context, section):
    """Возвращает 'active', если текущая страница относится к разделу."""
    request = context.get('request')
    match = getattr(request, 'resolver_match', None)
    name = getattr(match, 'url_name', None) or ''
    if section in SECTION_PREFIXES:
        return 'active' if name.startswith(SECTION_PREFIXES[section]) else ''
    if section == 'reports':
        return 'active' if 'report' in name and name not in SECTIONS['consistency'] else ''
    return 'active' if name in SECTIONS.get(section, ()) else ''


@register.simple_tag
def review_queue_size(user):
    """Сколько файлов ждут проверки — для счётчика в меню.

    Один COUNT на страницу и только для проверяющих. Ошибка БД не должна
    ронять навигацию на всех страницах, поэтому она глушится.
    """
    if not access.is_reviewer(user):
        return 0
    try:
        from studies.models import StageStudyFile

        return StageStudyFile.objects.filter(status='UPLOADED').count()
    except Exception:  # noqa: BLE001 — счётчик не стоит падения страницы
        return 0


@register.simple_tag
def initials(user):
    """Две буквы для аватара: «ИП» из «Иван Петров», иначе из логина."""
    first = (user.first_name or '').strip()
    last = (user.last_name or '').strip()
    if first and last:
        return (first[0] + last[0]).upper()
    full = first or last or user.get_username()
    return full[:2].upper()
