"""Management-команда: отмечает, что у разметчиков есть разметка по задачам этапа.

Кладите файл как `studies/management/commands/mark_annotations_present.py`.

Сами файлы разметки на сервер не загружаются. Для выбранной доли задач этапа
создаётся запись `StageStudyFile` от имени разметчика со своим маленьким
текстовым файлом-заглушкой (`study_files/placeholders/...`). На сайте такие
задачи показываются как размеченные. У каждой записи свой файл, поэтому когда
`import_annotations` заменит заглушку настоящей разметкой и удалит старый файл,
остальные заглушки не пострадают.
Когда настоящие файлы будут готовы, `import_annotations` заменит заглушки
(статус UPLOADED → REPLACE), а остатки убираются флагом `--remove`.

Проверка (ничего не меняется):

    python manage.py mark_annotations_present --stage 3,6 \
        --share anastasia=100 --share rasul=80 --share vladimir=30 --share egor=20

Применить: то же самое с `--confirm`.
Убрать все заглушки этапов: `--stage 3,6 --remove --confirm`.

Какие задачи получают отметку: задачи этапа сортируются по названию снимка,
разметчик с долей P% получает первые round(N * P / 100). Поэтому 20% Егора
входят в 30% Владимира, а те в 80% Расула. Флаг `--order random --seed 1`
выбирает случайные задачи (воспроизводимо при том же seed).

Существующие записи разметчика (настоящие файлы) не трогаются и засчитываются
в его долю.
"""

import math
import random
from collections import Counter

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from studies.models import Stage, StageStudy, StageStudyFile, StageStudyStatus

User = get_user_model()

PLACEHOLDER_DIR = 'study_files/placeholders/'
PLACEHOLDER_TEXT = (
    'Заглушка: разметка по этой задаче есть у разметчика, '
    'но файл ещё не загружен на сервер.\n'
).encode('utf-8')


def parse_stages(values):
    ids = []
    for value in values:
        for part in str(value).split(','):
            part = part.strip()
            if not part:
                continue
            if not part.isdigit():
                raise CommandError(f'ID этапа должен быть числом: {part!r}')
            ids.append(int(part))
    return sorted(set(ids))


def parse_shares(values):
    shares = {}
    for value in values or []:
        if '=' not in value:
            raise CommandError(f'Ожидается разметчик=процент, получено {value!r}')
        who, pct = value.rsplit('=', 1)
        who, pct = who.strip(), pct.strip().rstrip('%')
        try:
            pct = float(pct.replace(',', '.'))
        except ValueError:
            raise CommandError(f'Процент не число: {value!r}')
        if not 0 <= pct <= 100:
            raise CommandError(f'Процент должен быть от 0 до 100: {value!r}')
        shares[who] = pct
    return shares


def resolve_annotator(name):
    """Находит разметчика по username, а если нет — по имени или фамилии."""
    exact = User.objects.filter(username__iexact=name)
    if exact.count() == 1:
        user = exact.get()
    else:
        found = list(User.objects.filter(
            Q(first_name__iexact=name) | Q(last_name__iexact=name)))
        if not found:
            raise CommandError(f'Не найден пользователь {name!r} (ни username, ни имя/фамилия).')
        if len(found) > 1:
            names = ', '.join(u.username for u in found)
            raise CommandError(f'{name!r} подходит нескольким пользователям: {names}. Укажите username.')
        user = found[0]
    if getattr(user, 'role', None) != 'ANNOTATOR':
        raise CommandError(f'У {user.username} роль {getattr(user, "role", None)}, нужна ANNOTATOR.')
    return user


def share_count(total, pct):
    return min(total, math.floor(total * pct / 100 + 0.5))


def write_placeholder(stage_study, user):
    name = f'{PLACEHOLDER_DIR}stage_{stage_study.stage_id}/{user.username}/{stage_study.pk}.txt'
    return default_storage.save(name, ContentFile(PLACEHOLDER_TEXT))


class Command(BaseCommand):
    help = 'Ставит записи-заглушки «разметка есть» для доли задач этапа (по умолчанию — только отчёт).'

    def add_arguments(self, parser):
        parser.add_argument('--stage', action='append', required=True,
                            help='ID этапа; можно через запятую (3,6) или несколько раз.')
        parser.add_argument('--share', action='append', default=[],
                            help='разметчик=процент, например rasul=80. Разметчик — username или имя.')
        parser.add_argument('--order', choices=['title', 'random'], default='title',
                            help='Как выбирать задачи: по названию снимка (по умолчанию) или случайно.')
        parser.add_argument('--seed', type=int, default=1, help='Seed для --order random.')
        parser.add_argument('--remove', action='store_true',
                            help='Удалить заглушки на этих этапах (настоящие файлы не трогаются).')
        parser.add_argument('--confirm', action='store_true',
                            help='Применить. Без флага — только отчёт.')

    def handle(self, *args, **opts):
        stage_ids = parse_stages(opts['stage'])
        stages = list(Stage.objects.filter(pk__in=stage_ids).order_by('order', 'pk'))
        missing = set(stage_ids) - {s.pk for s in stages}
        if missing:
            raise CommandError(f'Нет этапов с ID: {sorted(missing)}')

        mode = 'ПРИМЕНЕНИЕ' if opts['confirm'] else 'Проверка (ничего не изменено)'
        self.stdout.write(self.style.MIGRATE_HEADING(mode))

        if opts['remove']:
            return self.remove(stages, opts['confirm'])

        shares = parse_shares(opts['share'])
        if not shares:
            raise CommandError('Укажите хотя бы один --share разметчик=процент.')
        annotators = [(resolve_annotator(name), pct) for name, pct in shares.items()]
        dupes = [u.username for u, n in Counter(u for u, _ in annotators).items() if n > 1]
        if dupes:
            raise CommandError(f'Разметчик указан дважды: {dupes}')

        plan = []  # (stage_study, user)
        for stage in stages:
            tasks = list(StageStudy.objects.filter(stage=stage)
                         .select_related('study').order_by('study__title', 'pk'))
            if opts['order'] == 'random':
                random.Random(f'{opts["seed"]}-{stage.pk}').shuffle(tasks)
            self.stdout.write(f'\n{stage.pk}: {stage.name} — задач: {len(tasks)}')
            if not tasks:
                continue
            has_file = set(StageStudyFile.objects.filter(stage_study__stage=stage)
                           .values_list('stage_study_id', 'annotator_id'))
            for user, pct in annotators:
                target = share_count(len(tasks), pct)
                chosen = tasks[:target]
                new = [ss for ss in chosen if (ss.pk, user.pk) not in has_file]
                plan += [(ss, user) for ss in new]
                self.stdout.write(
                    f'  {user.username:<12} {pct:>5g}% → {target:>4} задач; '
                    f'уже есть файлов: {target - len(new)}, создать заглушек: {len(new)}')

        to_start = {ss.pk for ss, _ in plan if ss.status == StageStudyStatus.NEW}
        self.stdout.write(f'\nВсего заглушек: {len(plan)}; задач перейдёт «Новое» → «В работе»: {len(to_start)}')

        if not opts['confirm']:
            self.stdout.write('Для применения повторите команду с --confirm.')
            return

        written = []
        try:
            records = []
            for ss, user in plan:
                name = write_placeholder(ss, user)
                written.append(name)
                records.append(StageStudyFile(stage_study=ss, annotator=user, file=name,
                                              status=StageStudyFile.FileStatus.UPLOADED))
            with transaction.atomic():
                StageStudyFile.objects.bulk_create(records)
                StageStudy.objects.filter(pk__in=to_start, status=StageStudyStatus.NEW) \
                    .update(status=StageStudyStatus.IN_PROGRESS)
        except Exception:
            for name in written:
                default_storage.delete(name)
            raise
        self.stdout.write(self.style.SUCCESS(f'Создано заглушек: {len(plan)}'))

    def remove(self, stages, confirm):
        stubs = StageStudyFile.objects.filter(stage_study__stage__in=stages,
                                              file__startswith=PLACEHOLDER_DIR)
        by = Counter(stubs.values_list('stage_study__stage_id', 'annotator__username'))
        for (stage_id, username), n in sorted(by.items()):
            self.stdout.write(f'  этап {stage_id}, {username}: {n}')
        task_ids = set(stubs.values_list('stage_study_id', flat=True))
        self.stdout.write(f'Всего заглушек к удалению: {sum(by.values())}')
        if not confirm:
            self.stdout.write('Для удаления повторите команду с --confirm.')
            return
        names = list(stubs.values_list('file', flat=True))
        with transaction.atomic():
            deleted, _ = stubs.delete()
            # Задачи, у которых после удаления не осталось файлов и которые
            # стоят «В работе», возвращаются в «Новое».
            StageStudy.objects.filter(pk__in=task_ids, status=StageStudyStatus.IN_PROGRESS,
                                      files__isnull=True).update(status=StageStudyStatus.NEW)
        for name in names:
            try:
                default_storage.delete(name)
            except OSError:
                pass
        self.stdout.write(self.style.SUCCESS(f'Удалено заглушек: {deleted}'))