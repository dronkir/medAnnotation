"""Главная страница и профиль."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import redirect, render

from studies.models import Stage, StageStudy, StageStudyFile, Study

from . import access
from .forms import ProfileForm

TASK_STATUSES = ('NEW', 'IN_PROGRESS', 'UNDER_REVIEW', 'APPROVED', 'REJECTED')


def stage_progress():
    """Этапы с числом задач в каждом статусе — для главной и управления."""
    counters = {
        f'n_{status.lower()}': Count(
            'stage_studies', filter=Q(stage_studies__status=status))
        for status in TASK_STATUSES
    }
    stages = list(Stage.objects.annotate(total=Count('stage_studies'), **counters))
    for stage in stages:
        stage.done_pct = round(100 * stage.n_approved / stage.total) if stage.total else 0
    return stages


@login_required
def home(request):
    user = request.user
    context = {'stages': stage_progress()}

    if access.is_annotator(user):
        files = (StageStudyFile.objects
                 .filter(annotator=user)
                 .select_related('stage_study__stage', 'stage_study__study')
                 .order_by('-uploaded_at'))
        context.update(
            rework_files=[f for f in files if f.status == 'REJECTED'],
            waiting_files=[f for f in files if f.status == 'UPLOADED'],
            accepted_files=[f for f in files if f.status == 'ACCEPTED'][:10],
            accepted_total=sum(1 for f in files if f.status == 'ACCEPTED'),
        )

    if access.is_reviewer(user):
        queue = (StageStudyFile.objects
                 .filter(status='UPLOADED')
                 .select_related('stage_study__stage', 'stage_study__study', 'annotator')
                 .order_by('uploaded_at'))
        context.update(queue_preview=queue[:6], queue_total=queue.count())

    if access.is_manager(user):
        from django.contrib.auth import get_user_model

        context.update(
            users_total=get_user_model().objects.filter(is_active=True).count(),
            studies_total=Study.objects.count(),
            tasks_total=StageStudy.objects.count(),
            orphan_studies=Study.objects.exclude(
                pk__in=StageStudy.objects.values('study')).count(),
        )

    return render(request, 'workspace/home.html', context)


@login_required
def profile(request):
    form = ProfileForm(request.POST or None, instance=request.user)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Профиль сохранён.')
        return redirect('profile')
    return render(request, 'workspace/profile.html', {'form': form})
