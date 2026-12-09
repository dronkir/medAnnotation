"""Раздел «Управление»: всё, за чем раньше ходили в /admin/.

Пользователи, этапы, снимки, задачи (снимок в этапе), диагнозы и группы.
Доступ — роль ADMIN или superuser.
"""

from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, ProtectedError, Q, RestrictedError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from diagnoses.models import Diagnosis
from studies.models import Stage, StageStudy, Study, TagGroup

from .access import manager_required
from .forms import (
    AddToStageForm, DiagnosisForm, StageForm, StudyForm, TagGroupForm,
    TaskForm, UserCreateForm, UserEditForm, UserPasswordForm,
)
from .utils import deletion_summary, paginate, safe_next
from .views import stage_progress

User = get_user_model()


# ── Общие куски ───────────────────────────────────────────────────────────────

def _crumbs(*items):
    """Хлебные крошки раздела: всегда начинаются с «Управление»."""
    return [('Управление', reverse('manage_index')), *items]


def _form_page(request, form, *, title, crumbs, back_url, submit='Сохранить',
               delete_url=None, intro=None):
    return render(request, 'workspace/manage/form.html', {
        'form': form,
        'title': title,
        'crumbs': crumbs,
        'back_url': back_url,
        'submit': submit,
        'delete_url': delete_url,
        'intro': intro,
    })


def _confirm_delete(request, obj, *, what, back_url, done_url, crumbs, note=None):
    summary, protected = deletion_summary(obj)
    if request.method == 'POST' and not protected:
        label = str(obj)
        try:
            obj.delete()
        except (ProtectedError, RestrictedError):
            messages.error(request, f'«{label}» нельзя удалить: на него ссылаются другие записи.')
            return redirect(back_url)
        messages.success(request, f'{what} «{label}» удалён(а).')
        return redirect(done_url)
    return render(request, 'workspace/manage/confirm_delete.html', {
        'obj': obj,
        'what': what,
        'summary': summary,
        'protected': protected[:20],
        'protected_more': max(0, len(protected) - 20),
        'back_url': back_url,
        'crumbs': crumbs,
        'note': note,
    })


def _create_tasks(stage, studies):
    """Создаёт задачи «снимок в этапе», пропуская уже существующие."""
    existing = set(StageStudy.objects.filter(
        stage=stage, study__in=studies).values_list('study_id', flat=True))
    new = [StageStudy(stage=stage, study=s) for s in studies if s.pk not in existing]
    StageStudy.objects.bulk_create(new)
    return len(new), len(existing)


# ── Обзор ─────────────────────────────────────────────────────────────────────

@manager_required
def manage_index(request):
    roles = dict(User.Roles.choices)
    by_role = (User.objects.filter(is_active=True)
               .values('role').annotate(n=Count('pk')).order_by('role'))
    return render(request, 'workspace/manage/index.html', {
        'roles': [(roles.get(r['role'], r['role']), r['n']) for r in by_role],
        'users_inactive': User.objects.filter(is_active=False).count(),
        'stages': stage_progress(),
        'studies_total': Study.objects.count(),
        'orphan_studies': Study.objects.exclude(
            pk__in=StageStudy.objects.values('study')).count(),
        'diagnoses_total': Diagnosis.objects.count(),
        'taggroups_total': TagGroup.objects.count(),
    })


# ── Пользователи ──────────────────────────────────────────────────────────────

def _guard_user(request, target):
    """Администратор проекта не трогает системного администратора."""
    if target.is_superuser and not request.user.is_superuser:
        raise PermissionDenied('Системного администратора меняют только через /admin/.')


@manager_required
def user_list(request):
    users = User.objects.order_by('-is_active', 'last_name', 'first_name', 'username')
    q = request.GET.get('q', '').strip()
    if q:
        users = users.filter(
            Q(username__icontains=q) | Q(first_name__icontains=q)
            | Q(last_name__icontains=q) | Q(email__icontains=q))
    role = request.GET.get('role', '')
    if role:
        users = users.filter(role=role)
    state = request.GET.get('state', 'active')
    if state == 'active':
        users = users.filter(is_active=True)
    elif state == 'inactive':
        users = users.filter(is_active=False)

    page, query = paginate(request, users)
    return render(request, 'workspace/manage/user_list.html', {
        'page': page, 'query': query, 'q': q, 'role': role, 'state': state,
        'role_choices': User.Roles.choices,
        'crumbs': _crumbs(),
    })


@manager_required
def user_create(request):
    form = UserCreateForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        user = form.save()
        messages.success(
            request,
            f'Пользователь {user.get_username()} создан. Передайте ему логин и пароль — '
            f'после входа он сможет сменить пароль сам.')
        return redirect('manage_users')
    return _form_page(
        request, form,
        title='Новый пользователь',
        crumbs=_crumbs(('Пользователи', reverse('manage_users'))),
        back_url=reverse('manage_users'),
        submit='Создать пользователя')


@manager_required
def user_edit(request, pk):
    target = get_object_or_404(User, pk=pk)
    _guard_user(request, target)
    is_self = target.pk == request.user.pk

    form = UserEditForm(request.POST or None, instance=target)
    if is_self and not request.user.is_superuser:
        # Иначе можно случайно отобрать у себя доступ к этой же странице.
        form.fields['role'].disabled = True
        form.fields['is_active'].disabled = True
        form.fields['role'].help_text = 'Свою роль поменять нельзя.'

    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, f'Изменения для {target.get_username()} сохранены.')
        return redirect('manage_users')

    return _form_page(
        request, form,
        title=target.get_full_name() or target.get_username(),
        crumbs=_crumbs(('Пользователи', reverse('manage_users'))),
        back_url=reverse('manage_users'),
        intro={'kind': 'user', 'target': target},
    )


@manager_required
def user_password(request, pk):
    target = get_object_or_404(User, pk=pk)
    _guard_user(request, target)
    form = UserPasswordForm(target, request.POST or None)
    if request.method == 'POST' and form.is_valid():
        form.save()
        if target.pk == request.user.pk:
            update_session_auth_hash(request, target)
        messages.success(request, f'Пароль для {target.get_username()} изменён.')
        return redirect('manage_users')
    return _form_page(
        request, form,
        title=f'Новый пароль: {target.get_username()}',
        crumbs=_crumbs(('Пользователи', reverse('manage_users')),
                       (target.get_username(), reverse('manage_user_edit', args=[pk]))),
        back_url=reverse('manage_user_edit', args=[pk]),
        submit='Установить пароль')


# ── Этапы и задачи ────────────────────────────────────────────────────────────

@manager_required
def stage_list(request):
    stages = stage_progress()
    dx = dict(Diagnosis.objects.values_list('stage').annotate(n=Count('pk')))
    for stage in stages:
        stage.diagnoses_total = dx.get(stage.pk, 0)
    return render(request, 'workspace/manage/stage_list.html', {
        'stages': stages, 'crumbs': _crumbs(),
    })


@manager_required
def stage_create(request):
    form = StageForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        stage = form.save()
        messages.success(request, f'Этап «{stage}» создан. Добавьте в него снимки.')
        return redirect('manage_stage_add_studies', pk=stage.pk)
    return _form_page(
        request, form, title='Новый этап',
        crumbs=_crumbs(('Этапы', reverse('manage_stages'))),
        back_url=reverse('manage_stages'), submit='Создать этап')


@manager_required
def stage_edit(request, pk):
    stage = get_object_or_404(Stage, pk=pk)
    form = StageForm(request.POST or None, instance=stage)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Этап сохранён.')
        return redirect('manage_stage_tasks', pk=pk)
    return _form_page(
        request, form, title=f'Этап «{stage}»',
        crumbs=_crumbs(('Этапы', reverse('manage_stages')),
                       (str(stage), reverse('manage_stage_tasks', args=[pk]))),
        back_url=reverse('manage_stage_tasks', args=[pk]),
        delete_url=reverse('manage_stage_delete', args=[pk]))


@manager_required
def stage_delete(request, pk):
    stage = get_object_or_404(Stage, pk=pk)
    return _confirm_delete(
        request, stage, what='Этап',
        back_url=reverse('manage_stage_edit', args=[pk]),
        done_url=reverse('manage_stages'),
        crumbs=_crumbs(('Этапы', reverse('manage_stages')),
                       (str(stage), reverse('manage_stage_tasks', args=[pk]))),
        note='Снимки останутся в системе — удалятся только задачи этого этапа '
             'вместе с загруженными в них разметками и отметками.')


@manager_required
def stage_tasks(request, pk):
    stage = get_object_or_404(Stage, pk=pk)
    tasks = (StageStudy.objects.filter(stage=stage)
             .select_related('study')
             .annotate(files_total=Count('files'))
             .order_by('study__title'))
    q = request.GET.get('q', '').strip()
    if q:
        tasks = tasks.filter(study__title__icontains=q)
    status = request.GET.get('status', '')
    if status:
        tasks = tasks.filter(status=status)
    page, query = paginate(request, tasks)
    return render(request, 'workspace/manage/stage_tasks.html', {
        'stage': stage, 'page': page, 'query': query, 'q': q, 'status': status,
        'statuses': (('NEW', 'Новые'), ('IN_PROGRESS', 'В работе'),
                     ('UNDER_REVIEW', 'На проверке'), ('APPROVED', 'Принятые'),
                     ('REJECTED', 'Отклонённые')),
        'crumbs': _crumbs(('Этапы', reverse('manage_stages'))),
    })


@manager_required
def stage_add_studies(request, pk):
    stage = get_object_or_404(Stage, pk=pk)
    back = reverse('manage_stage_tasks', args=[pk])

    if request.method == 'POST':
        ids = [i for i in request.POST.getlist('studies') if i.isdigit()]
        studies = list(Study.objects.filter(pk__in=ids))
        if not studies:
            messages.error(request, 'Отметьте хотя бы один снимок.')
            return redirect(request.get_full_path())
        created, skipped = _create_tasks(stage, studies)
        msg = f'В этап «{stage}» добавлено задач: {created}.'
        if skipped:
            msg += f' Уже были в этапе: {skipped}.'
        messages.success(request, msg)
        return redirect(back)

    studies = (Study.objects
               .exclude(pk__in=StageStudy.objects.filter(stage=stage).values('study'))
               .order_by('title'))
    q = request.GET.get('q', '').strip()
    if q:
        studies = studies.filter(title__icontains=q)
    page, query = paginate(request, studies, per_page=100)
    return render(request, 'workspace/manage/stage_add_studies.html', {
        'stage': stage, 'page': page, 'query': query, 'q': q, 'back_url': back,
        'crumbs': _crumbs(('Этапы', reverse('manage_stages')), (str(stage), back)),
    })


@manager_required
def task_edit(request, pk):
    task = get_object_or_404(StageStudy.objects.select_related('stage', 'study'), pk=pk)
    back = safe_next(request, reverse('manage_stage_tasks', args=[task.stage_id]))
    form = TaskForm(request.POST or None, instance=task)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Задача сохранена.')
        return redirect(back)
    return _form_page(
        request, form, title=f'Задача: {task.study}',
        crumbs=_crumbs(('Этапы', reverse('manage_stages')),
                       (str(task.stage), reverse('manage_stage_tasks', args=[task.stage_id]))),
        back_url=back,
        delete_url=reverse('manage_task_delete', args=[pk]),
        intro={'kind': 'task', 'task': task})


@manager_required
def task_delete(request, pk):
    task = get_object_or_404(StageStudy.objects.select_related('stage', 'study'), pk=pk)
    stage_url = reverse('manage_stage_tasks', args=[task.stage_id])
    return _confirm_delete(
        request, task, what='Задача',
        back_url=reverse('manage_task_edit', args=[pk]),
        done_url=stage_url,
        crumbs=_crumbs(('Этапы', reverse('manage_stages')), (str(task.stage), stage_url)),
        note='Снимок останется в системе и в других этапах.')


# ── Снимки ────────────────────────────────────────────────────────────────────

@manager_required
def study_list(request):
    studies = Study.objects.order_by('title')
    q = request.GET.get('q', '').strip()
    if q:
        studies = studies.filter(title__icontains=q)
    scope = request.GET.get('scope', '')
    if scope == 'orphan':
        studies = studies.exclude(pk__in=StageStudy.objects.values('study'))

    page, query = paginate(request, studies)
    # Этапы для снимков текущей страницы — одним запросом, без N+1.
    tasks = (StageStudy.objects
             .filter(study__in=list(page.object_list))
             .select_related('stage'))
    by_study = {}
    for task in tasks:
        by_study.setdefault(task.study_id, []).append(task)
    for study in page.object_list:
        study.tasks = by_study.get(study.pk, [])

    return render(request, 'workspace/manage/study_list.html', {
        'page': page, 'query': query, 'q': q, 'scope': scope,
        'stages': Stage.objects.all(),
        'crumbs': _crumbs(),
    })


@manager_required
def study_add_to_stage(request):
    if request.method != 'POST':
        return redirect('manage_studies')
    form = AddToStageForm(request.POST)
    back = safe_next(request, reverse('manage_studies'))
    if not form.is_valid():
        messages.error(request, 'Выберите этап и отметьте хотя бы один снимок.')
        return redirect(back)
    stage = form.cleaned_data['stage']
    created, skipped = _create_tasks(stage, list(form.cleaned_data['studies']))
    msg = f'В этап «{stage}» добавлено задач: {created}.'
    if skipped:
        msg += f' Уже были в этапе: {skipped}.'
    messages.success(request, msg)
    return redirect(back)


@manager_required
def study_create(request):
    form = StudyForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            study = form.save()
            created, _ = _create_tasks_for_study(study, form.cleaned_data['stages'])
        msg = f'Снимок «{study}» добавлен.'
        if created:
            msg += f' Задач создано: {created}.'
        messages.success(request, msg)
        if 'add_another' in request.POST:
            return redirect('manage_study_create')
        return redirect('manage_studies')
    return _form_page(
        request, form, title='Новый снимок',
        crumbs=_crumbs(('Снимки', reverse('manage_studies'))),
        back_url=reverse('manage_studies'), submit='Добавить снимок',
        intro={'kind': 'study_create'})


def _create_tasks_for_study(study, stages):
    created = 0
    for stage in stages:
        try:
            _, was_created = StageStudy.objects.get_or_create(stage=stage, study=study)
        except IntegrityError:
            continue
        created += was_created
    return created, len(stages) - created


@manager_required
def study_edit(request, pk):
    study = get_object_or_404(Study, pk=pk)
    form = StudyForm(request.POST or None, request.FILES or None, instance=study)
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            form.save()
            created, _ = _create_tasks_for_study(study, form.cleaned_data['stages'])
        msg = 'Снимок сохранён.'
        if created:
            msg += f' Добавлен в этапы: {created}.'
        messages.success(request, msg)
        return redirect(safe_next(request, reverse('manage_studies')))
    tasks = StageStudy.objects.filter(study=study).select_related('stage')
    return _form_page(
        request, form, title=f'Снимок «{study}»',
        crumbs=_crumbs(('Снимки', reverse('manage_studies'))),
        back_url=reverse('manage_studies'),
        delete_url=reverse('manage_study_delete', args=[pk]),
        intro={'kind': 'study', 'tasks': tasks})


@manager_required
def study_delete(request, pk):
    study = get_object_or_404(Study, pk=pk)
    return _confirm_delete(
        request, study, what='Снимок',
        back_url=reverse('manage_study_edit', args=[pk]),
        done_url=reverse('manage_studies'),
        crumbs=_crumbs(('Снимки', reverse('manage_studies'))),
        note='Файлы на диске сервера не удаляются — только записи в базе.')


# ── Диагнозы и группы ─────────────────────────────────────────────────────────

@manager_required
def diagnosis_list(request):
    diagnoses = Diagnosis.objects.select_related('stage', 'tag_group').order_by(
        'stage__order', 'stage__pk', 'tag_group__name', 'diagnosis_text')
    stage_id = request.GET.get('stage', '')
    if stage_id.isdigit():
        diagnoses = diagnoses.filter(stage_id=stage_id)
    return render(request, 'workspace/manage/diagnosis_list.html', {
        'diagnoses': diagnoses,
        'stages': Stage.objects.all(),
        'stage_id': stage_id,
        'taggroups': TagGroup.objects.order_by('name'),
        'crumbs': _crumbs(),
    })


def _dx_back(request):
    return safe_next(request, reverse('manage_diagnoses'))


@manager_required
def diagnosis_create(request):
    initial = {}
    if request.GET.get('stage', '').isdigit():
        initial['stage'] = request.GET['stage']
    form = DiagnosisForm(request.POST or None, initial=initial)
    if request.method == 'POST' and form.is_valid():
        dx = form.save()
        messages.success(request, f'Диагноз «{dx}» добавлен.')
        if 'add_another' in request.POST:
            url = reverse('manage_diagnosis_create')
            stage = form.cleaned_data.get('stage')
            return redirect(f'{url}?stage={stage.pk}' if stage else url)
        return redirect(_dx_back(request))
    return _form_page(
        request, form, title='Новый диагноз',
        crumbs=_crumbs(('Диагнозы', reverse('manage_diagnoses'))),
        back_url=_dx_back(request), submit='Добавить диагноз',
        intro={'kind': 'add_another'})


@manager_required
def diagnosis_edit(request, pk):
    dx = get_object_or_404(Diagnosis, pk=pk)
    form = DiagnosisForm(request.POST or None, instance=dx)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Диагноз сохранён.')
        return redirect(_dx_back(request))
    return _form_page(
        request, form, title=f'Диагноз «{dx}»',
        crumbs=_crumbs(('Диагнозы', reverse('manage_diagnoses'))),
        back_url=_dx_back(request),
        delete_url=reverse('manage_diagnosis_delete', args=[pk]))


@manager_required
def diagnosis_delete(request, pk):
    dx = get_object_or_404(Diagnosis, pk=pk)
    return _confirm_delete(
        request, dx, what='Диагноз',
        back_url=reverse('manage_diagnosis_edit', args=[pk]),
        done_url=reverse('manage_diagnoses'),
        crumbs=_crumbs(('Диагнозы', reverse('manage_diagnoses'))),
        note='Вместе с диагнозом удалятся все отметки экспертов по нему.')


@manager_required
def taggroup_create(request):
    form = TagGroupForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        group = form.save()
        messages.success(request, f'Группа «{group}» создана.')
        return redirect('manage_diagnoses')
    return _form_page(
        request, form, title='Новая группа диагнозов',
        crumbs=_crumbs(('Диагнозы', reverse('manage_diagnoses'))),
        back_url=reverse('manage_diagnoses'), submit='Создать группу')


@manager_required
def taggroup_edit(request, pk):
    group = get_object_or_404(TagGroup, pk=pk)
    form = TagGroupForm(request.POST or None, instance=group)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Группа сохранена.')
        return redirect('manage_diagnoses')
    return _form_page(
        request, form, title=f'Группа «{group}»',
        crumbs=_crumbs(('Диагнозы', reverse('manage_diagnoses'))),
        back_url=reverse('manage_diagnoses'),
        delete_url=reverse('manage_taggroup_delete', args=[pk]))


@manager_required
def taggroup_delete(request, pk):
    group = get_object_or_404(TagGroup, pk=pk)
    return _confirm_delete(
        request, group, what='Группа',
        back_url=reverse('manage_taggroup_edit', args=[pk]),
        done_url=reverse('manage_diagnoses'),
        crumbs=_crumbs(('Диагнозы', reverse('manage_diagnoses'))))
