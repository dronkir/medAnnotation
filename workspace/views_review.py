"""Проверка файлов разметки экспертом (находка D-4).

Раньше `finish_annotation` переводил задачу в UNDER_REVIEW, и дальше
статусы файлов меняли руками в /admin/. Теперь у проверяющих есть
очередь и две кнопки.

Как меняется статус задачи после решения по файлу:
    • хотя бы один файл отклонён → задача возвращается в IN_PROGRESS,
      чтобы разметчик мог заменить файл и снова нажать «Отправить
      на проверку» (finish_annotation работает только из IN_PROGRESS);
    • все файлы приняты → APPROVED;
    • решение пересмотрели после APPROVED → снова UNDER_REVIEW.
"""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from studies.models import Stage, StageStudyFile

from .access import reviewer_required
from .forms import ReviewForm
from .utils import model_has_field, paginate, safe_next

TABS = (
    ('UPLOADED', 'Ждут проверки'),
    ('REJECTED', 'Отклонённые'),
    ('ACCEPTED', 'Принятые'),
)


def sync_task_status(task):
    """Выставляет статус задачи по статусам её файлов. Возвращает новый статус."""
    statuses = set(task.files.values_list('status', flat=True))
    if 'REJECTED' in statuses:
        new_status = 'IN_PROGRESS'
    elif statuses and statuses <= {'ACCEPTED'}:
        new_status = 'APPROVED'
    elif task.status == 'APPROVED':
        new_status = 'UNDER_REVIEW'
    else:
        new_status = task.status

    if new_status != task.status:
        task.status = new_status
        task.save(update_fields=['status'])
    return new_status


@reviewer_required
def review_queue(request):
    tab = request.GET.get('status', 'UPLOADED')
    if tab not in dict(TABS):
        tab = 'UPLOADED'

    files = (StageStudyFile.objects
             .filter(status=tab)
             .select_related('stage_study__stage', 'stage_study__study', 'annotator'))
    # Очередь — сначала самые старые, архивы — сначала свежие.
    files = files.order_by('uploaded_at' if tab == 'UPLOADED' else '-uploaded_at')

    stage_id = request.GET.get('stage')
    if stage_id and stage_id.isdigit():
        files = files.filter(stage_study__stage_id=stage_id)

    page, query = paginate(request, files, per_page=30)
    counts = {
        status: StageStudyFile.objects.filter(status=status).count()
        for status, _ in TABS
    }
    return render(request, 'workspace/review_queue.html', {
        'page': page,
        'query': query,
        'tab': tab,
        'tabs': [(s, label, counts[s]) for s, label in TABS],
        'stages': Stage.objects.all(),
        'stage_id': stage_id or '',
    })


@reviewer_required
@require_POST
def review_file(request, pk):
    annotation = get_object_or_404(
        StageStudyFile.objects.select_related('stage_study', 'annotator'), pk=pk)
    back = safe_next(request, reverse('review_queue'))

    form = ReviewForm(request.POST)
    if not form.is_valid():
        for error in form.non_field_errors() or ['Не удалось разобрать решение.']:
            messages.error(request, error)
        return redirect(back)

    accept = form.cleaned_data['decision'] == ReviewForm.ACCEPT
    annotation.status = 'ACCEPTED' if accept else 'REJECTED'
    annotation.review_comment = form.cleaned_data['comment'].strip()
    fields = ['status', 'review_comment']
    # Поля «кто/когда проверил» заполняем, если они есть в модели (D-5).
    if model_has_field(StageStudyFile, 'reviewed_by'):
        annotation.reviewed_by = request.user
        fields.append('reviewed_by')
    if model_has_field(StageStudyFile, 'reviewed_at'):
        annotation.reviewed_at = timezone.now()
        fields.append('reviewed_at')

    with transaction.atomic():
        annotation.save(update_fields=fields)
        task_status = sync_task_status(annotation.stage_study)

    who = annotation.annotator.get_full_name() or annotation.annotator.get_username()
    if accept:
        tail = ' Все файлы задачи приняты — задача закрыта.' if task_status == 'APPROVED' else ''
        messages.success(request, f'Файл ({who}) принят.{tail}')
    else:
        messages.warning(request, f'Файл ({who}) отклонён, задача возвращена в работу.')
    return redirect(back)
