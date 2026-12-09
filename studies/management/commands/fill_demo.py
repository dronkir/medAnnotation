"""Management-команда: заполняет этапы демо-задачами и разметками.

Кладите файл как `studies/management/commands/fill_demo.py`
(пустые `__init__.py` в `management/` и `management/commands/` уже есть
рядом с `export_annotations.py`).

Что делает:
    1. Доводит число задач на этапах до нужного: по умолчанию первые три этапа
       (по полю `order`) — 94 задачи, следующие три — 100. Недостающие этапы
       создаются, существующие задачи не удаляются.
    2. Этапу без диагнозов копирует диагнозы одноимённого этапа другой волны
       («… этап 1» -> «… этап 2»). Если копировать не с чего, матрицы этого
       этапа не заполняются — диагнозы команда не выдумывает.
    3. Каждой задаче проставляет «загруженный» снимок и файл разметки от каждого
       разметчика. Сами файлы на диск НЕ пишутся — в БД лежат только имена,
       поэтому интерфейс выглядит так, будто всё загружено, но скачивание
       отдаст 404.
    4. Заполняет матрицы: отметки каждого эксперта, историю изменений
       и итоговую матрицу. У экспертов есть небольшие расхождения, чтобы
       страница «Расхождения» не была пустой.
    5. Переводит задачи в «Принято», файлы разметчиков — в «Принят».

Повторный запуск безопасен: задачи только доливаются до цели, а матрицы
заполняются там, где они пусты. `--force` перегенерирует отметки заново.

Примеры:
    python manage.py fill_demo --dry-run
    python manage.py fill_demo
    python manage.py fill_demo --counts 94,94,94,100,100,100 --seed 7
    python manage.py fill_demo --force
"""

import random
import re
from contextlib import contextmanager
from datetime import timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import models, transaction
from django.utils import timezone

from studies.models import Stage, StageStudy, StageStudyFile, StageStudyStatus, Study

User = get_user_model()

DEFAULT_COUNTS = (94, 94, 94, 100, 100, 100)

# Зубы с 1-го по 7-й в каждом квадранте — как в таблицах «Проверка разметки».
TEETH = [q * 10 + n for q in (1, 2, 3, 4) for n in range(1, 8)]

ANNOTATION_FILENAME = 'Segmentation.seg.nrrd'

# «Коронки/Импланты/Штифты этап 2» -> «коронки/импланты/штифты»: по этой основе
# этапы разных волн считаются одним и тем же этапом.
WAVE_SUFFIX = re.compile(r'\s*этап\s*\d+\s*$', re.IGNORECASE)

DEMO_ANNOTATORS = (
    ('anastasia', 'Анастасия', ''),
    ('vladimir', 'Владимир', ''),
    ('egor', 'Егор', ''),
    ('rasul', 'Расул', ''),
)
DEMO_EXPERTS = (
    ('expert1', 'Эксперт', 'Первый'),
    ('expert2', 'Эксперт', 'Второй'),
)
DEMO_PASSWORD = 'demo12345'

# Синтетические ФИО: реальные данные пациентов в демо класть незачем (152-ФЗ).
SURNAMES = (
    'Абрамов', 'Белов', 'Васильев', 'Григорьев', 'Данилов', 'Егоров', 'Жуков',
    'Зайцев', 'Ильин', 'Кузнецов', 'Лебедев', 'Морозов', 'Никитин', 'Орлов',
    'Павлов', 'Романов', 'Соколов', 'Тимофеев', 'Уваров', 'Фёдоров', 'Харитонов',
    'Цветков', 'Чернов', 'Шилов', 'Щукин', 'Юдин', 'Яковлев', 'Беляев',
    'Медведев', 'Козлов', 'Новиков', 'Волков', 'Смирнов', 'Попов', 'Макаров',
)
MALE_NAMES = (
    'Александр', 'Дмитрий', 'Сергей', 'Андрей', 'Михаил', 'Иван', 'Николай',
    'Алексей', 'Владимир', 'Павел', 'Роман', 'Виктор', 'Егор', 'Артём',
)
FEMALE_NAMES = (
    'Анна', 'Мария', 'Елена', 'Ольга', 'Наталья', 'Татьяна', 'Ирина',
    'Светлана', 'Екатерина', 'Юлия', 'Вероника', 'Дарья', 'Аида', 'Инна',
)
FATHER_NAMES = (
    'Александр', 'Дмитрий', 'Сергей', 'Андрей', 'Михаил', 'Иван', 'Николай',
    'Алексей', 'Владимир', 'Павел', 'Роман', 'Виктор', 'Петр', 'Юрий',
)


def patronymic(father: str, female: bool) -> str:
    """Отчество по имени отца с основными исключениями."""
    irregular = {'Петр': 'Петров', 'Юрий': 'Юрьев', 'Николай': 'Николаев',
                 'Алексей': 'Алексеев', 'Андрей': 'Андреев', 'Сергей': 'Сергеев'}
    stem = irregular.get(father, father + 'ов')
    return stem + ('на' if female else 'ич')


def make_title(rng: random.Random) -> str:
    """Имя снимка в формате реестра: Фамилия_Имя_Отчество_ГГГГ_ММ_ДД."""
    female = rng.random() < 0.55
    surname = rng.choice(SURNAMES) + ('а' if female else '')
    name = rng.choice(FEMALE_NAMES if female else MALE_NAMES)
    middle = patronymic(rng.choice(FATHER_NAMES), female)
    year = rng.randint(1945, 2008)
    return f'{surname}_{name}_{middle}_{year}_{rng.randint(1, 12):02d}_{rng.randint(1, 28):02d}'


def model_fields(model) -> dict:
    return {f.name: f for f in model._meta.get_fields() if getattr(f, 'concrete', False)}


def placeholder_for(field):
    """Заглушка для обязательного поля, о котором команда не знает."""
    if isinstance(field, models.BooleanField):
        return False
    if isinstance(field, (models.IntegerField, models.FloatField, models.DecimalField)):
        return 0
    if isinstance(field, (models.CharField, models.TextField)):
        return ''
    return None


def create_filled(model, **values):
    """Создаёт объект, подставляя заглушки в незнакомые обязательные поля.

    Модели `studies` и `diagnoses` могут содержать поля, которых нет
    в тестах и шаблонах. Без этого команда падала бы на NOT NULL.
    """
    for name, field in model_fields(model).items():
        if name in values or field.primary_key or field.null or field.has_default():
            continue
        if getattr(field, 'auto_now', False) or getattr(field, 'auto_now_add', False):
            continue
        if field.is_relation:
            continue
        value = placeholder_for(field)
        if value is not None:
            values[name] = value
    return model.objects.create(**values)


@contextmanager
def manual_timestamps(*model_list):
    """Временно отключает auto_now/auto_now_add, чтобы проставить свои даты."""
    saved = []
    for model in model_list:
        for field in model._meta.concrete_fields:
            if isinstance(field, models.DateField) and (field.auto_now or field.auto_now_add):
                saved.append((field, field.auto_now, field.auto_now_add))
                field.auto_now = field.auto_now_add = False
    try:
        yield
    finally:
        for field, auto_now, auto_now_add in saved:
            field.auto_now, field.auto_now_add = auto_now, auto_now_add


def find_model(name, *, has, exclude=()):
    """Ищет модель по имени во всех приложениях, иначе — по набору полей."""
    all_models = apps.get_models()
    for model in all_models:
        if model.__name__ == name:
            return model
    for model in all_models:
        if set(has) <= set(model_fields(model)) and model.__name__ not in exclude:
            return model
    return None


def stage_base(name: str) -> str:
    return WAVE_SUFFIX.sub('', name).strip().lower()


def user_fk_name(model):
    """Имя FK на пользователя (expert, set_by, ...) или None."""
    for name, field in model_fields(model).items():
        if field.is_relation and field.related_model is User:
            return name
    return None


class Command(BaseCommand):
    help = 'Заполняет этапы демо-задачами, файлами разметки и матрицами диагнозов.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--counts',
            default=','.join(map(str, DEFAULT_COUNTS)),
            help='Сколько задач должно быть на этапах по порядку `order`, через запятую. '
                 'По умолчанию 94,94,94,100,100,100.')
        parser.add_argument('--seed', type=int, default=42, help='Сид генератора.')
        parser.add_argument(
            '--force', action='store_true',
            help='Перегенерировать отметки экспертов и итоговые матрицы, даже если они уже есть.')
        parser.add_argument(
            '--disagreement', type=float, default=0.06,
            help='Доля ячеек, где эксперт расходится с итогом (0..1). По умолчанию 0.06.')
        parser.add_argument('--dry-run', action='store_true', help='Показать план и откатить.')

    # ── основной поток ───────────────────────────────────────────────────────

    def handle(self, *args, **options):
        try:
            counts = [int(x) for x in options['counts'].split(',') if x.strip()]
        except ValueError as error:
            raise CommandError(f'--counts: ожидаются числа через запятую ({error})') from error
        if not counts or min(counts) < 0:
            raise CommandError('--counts: нужен хотя бы один неотрицательный счётчик.')

        self.rng = random.Random(options['seed'])
        self.force = options['force']
        self.disagreement = max(0.0, min(1.0, options['disagreement']))
        self.now = timezone.now()

        self.Diagnosis = apps.get_model('diagnoses', 'Diagnosis')
        self.Mark = apps.get_model('diagnoses', 'ToothDiagnosisMark')
        self.History = apps.get_model('diagnoses', 'ToothDiagnosisMarkHistory')
        self.Final = find_model(
            'FinalToothDiagnosisMark', has=('stage_study', 'diagnosis', 'tooth_number'),
            exclude=(self.Mark.__name__, self.History.__name__))

        with transaction.atomic():
            self.run(counts)
            if options['dry_run']:
                transaction.set_rollback(True)
                self.stdout.write(self.style.WARNING('Режим --dry-run: изменения откачены.'))

    def run(self, counts):
        annotators = self.ensure_users(User.Roles.ANNOTATOR, DEMO_ANNOTATORS)
        experts = self.ensure_users(User.Roles.EXPERT, DEMO_EXPERTS)
        stages = self.ensure_stages(len(counts))
        # Итог в интерфейсе ставит ADMIN (toggle_final_mark) — от его имени и пишем.
        self.final_author = (
            User.objects.filter(role=User.Roles.ADMIN, is_active=True).order_by('pk').first()
            or experts[0])
        no_matrix = []

        pool = self.study_pool(max(counts))

        self.stdout.write('')
        totals = dict(tasks=0, new_tasks=0, files=0, marks=0, final=0)
        for stage, target in zip(stages, counts):
            diagnoses = self.ensure_diagnoses(stage, stages)
            if not diagnoses:
                no_matrix.append(stage.name)
            new_tasks = self.top_up(stage, target, pool)
            stage_studies = list(
                StageStudy.objects.filter(stage=stage).select_related('study').order_by('pk'))

            stats = dict(files=0, marks=0, final=0)
            for index, stage_study in enumerate(stage_studies):
                when = self.timestamp(index, len(stage_studies), stage.order or stage.pk)
                stats['files'] += self.fill_files(stage_study, annotators, when)
                if diagnoses:
                    marks, final = self.fill_matrix(stage_study, diagnoses, experts, when)
                    stats['marks'] += marks
                    stats['final'] += final
                if stage_study.status != StageStudyStatus.APPROVED:
                    stage_study.status = StageStudyStatus.APPROVED
                    stage_study.save(update_fields=['status'])

            self.stdout.write(
                f'  {stage.name:<20} задач {len(stage_studies):>3} (новых {new_tasks:>3}) · '
                f'файлов +{stats["files"]:<4} отметок +{stats["marks"]:<5} итоговых +{stats["final"]}')
            totals['tasks'] += len(stage_studies)
            totals['new_tasks'] += new_tasks
            for key in stats:
                totals[key] += stats[key]

        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(
            f'Готово: задач {totals["tasks"]} (новых {totals["new_tasks"]}), '
            f'файлов разметки +{totals["files"]}, отметок экспертов +{totals["marks"]}, '
            f'итоговых отметок +{totals["final"]}.'))
        if self.Final is None:
            self.stdout.write(self.style.WARNING(
                'Модель итоговой матрицы не найдена — итог не заполнялся.'))
        else:
            self.stdout.write(f'Итоговые матрицы: {self.Final._meta.label}, автор {self.final_author}.')
        if no_matrix:
            self.stdout.write(self.style.WARNING(
                'Без диагнозов, матрицы не заполнены (задачи и файлы — заполнены): '
                + '; '.join(no_matrix)
                + '. Добавьте диагнозы в админке и запустите команду ещё раз.'))

    # ── пользователи, этапы, диагнозы ────────────────────────────────────────

    def ensure_users(self, role, demo):
        users = list(User.objects.filter(role=role, is_active=True).order_by('pk'))
        if users:
            return users
        for username, first, last in demo:
            user, created = User.objects.get_or_create(
                username=username, defaults={'first_name': first, 'last_name': last, 'role': role})
            if created:
                user.set_password(DEMO_PASSWORD)
                user.save()
            users.append(user)
        self.stdout.write(self.style.WARNING(
            f'Пользователей с ролью {role} не было — созданы демо: '
            f'{", ".join(u.username for u in users)} (пароль {DEMO_PASSWORD}).'))
        return users

    def ensure_stages(self, needed):
        stages = list(Stage.objects.order_by('order', 'pk'))
        next_order = (stages[-1].order if stages else 0) + 1
        while len(stages) < needed:
            stage = create_filled(Stage, name=f'Этап {next_order}', order=next_order)
            self.stdout.write(f'Создан этап «{stage.name}».')
            stages.append(stage)
            next_order += 1
        if len(stages) > needed:
            skipped = ', '.join(s.name for s in stages[needed:])
            self.stdout.write(self.style.WARNING(f'Не трогаю этапы сверх --counts: {skipped}.'))
        return stages[:needed]

    def ensure_diagnoses(self, stage, stages):
        """Диагнозы этапа; если их нет — копия с одноимённого этапа другой волны."""
        diagnoses = list(self.Diagnosis.objects.filter(stage=stage).order_by('pk'))
        if diagnoses:
            return diagnoses
        base = stage_base(stage.name)
        for donor in stages:
            if donor.pk == stage.pk or stage_base(donor.name) != base:
                continue
            source = list(self.Diagnosis.objects.filter(stage=donor).order_by('pk'))
            if not source:
                continue
            for d in source:
                diagnoses.append(create_filled(
                    self.Diagnosis, stage=stage, tag_group=d.tag_group,
                    diagnosis_text=d.diagnosis_text))
            self.stdout.write(
                f'  {stage.name}: диагнозы скопированы с «{donor.name}»: '
                f'{", ".join(d.diagnosis_text for d in source)}.')
            return diagnoses
        return []

    # ── задачи ───────────────────────────────────────────────────────────────

    def study_pool(self, size):
        """Общий пул снимков: один пациент проходит все этапы, как в реальности."""
        rng = random.Random(self.rng.random())
        titles, seen = [], set()
        while len(titles) < size:
            title = make_title(rng)
            if title not in seen:
                seen.add(title)
                titles.append(title)
        return titles

    def top_up(self, stage, target, pool):
        existing = StageStudy.objects.filter(stage=stage)
        missing = target - existing.count()
        if missing <= 0:
            return 0
        used_titles = set(existing.values_list('study__title', flat=True))
        created = 0
        source_field = Study._meta.get_field('source_file')
        for title in pool:
            if created == missing:
                break
            if title in used_titles:
                continue
            study = Study.objects.filter(title=title).first()
            if study is None:
                study = create_filled(Study, title=title)
            if not study.source_file:
                study.source_file.name = source_field.generate_filename(study, f'{title}.zip')
                study.save(update_fields=['source_file'])
            create_filled(StageStudy, stage=stage, study=study)
            used_titles.add(title)
            created += 1
        if created < missing:
            self.stdout.write(self.style.WARNING(
                f'  {stage.name}: удалось добавить только {created} из {missing} задач.'))
        return created

    def timestamp(self, index, total, stage_shift):
        """Даты загрузки размазаны по последним ~60 дням, этапы идут друг за другом."""
        days_back = 60 - stage_shift * 6 + (total - index) * 30 / max(total, 1)
        return self.now - timedelta(days=max(days_back, 1), minutes=self.rng.randint(0, 600))

    # ── файлы разметчиков ────────────────────────────────────────────────────

    def fill_files(self, stage_study, annotators, when):
        file_field = StageStudyFile._meta.get_field('file')
        fields = model_fields(StageStudyFile)
        existing = {
            f.annotator_id: f for f in StageStudyFile.objects.filter(stage_study=stage_study)}
        created = 0
        with manual_timestamps(StageStudyFile):
            for offset, annotator in enumerate(annotators):
                study_file = existing.get(annotator.pk)
                if study_file is None:
                    study_file = StageStudyFile(stage_study=stage_study, annotator=annotator)
                    study_file.file.name = file_field.generate_filename(
                        study_file, ANNOTATION_FILENAME)
                    if 'uploaded_at' in fields:
                        study_file.uploaded_at = when + timedelta(hours=offset * 5)
                    created += 1
                elif not study_file.file:
                    study_file.file.name = file_field.generate_filename(
                        study_file, ANNOTATION_FILENAME)
                study_file.status = StageStudyFile.FileStatus.ACCEPTED
                study_file.save()
        return created

    # ── матрицы ──────────────────────────────────────────────────────────────

    def truth_for(self, diagnoses):
        """«Истинная» картина по пациенту: что на каких зубах есть."""
        rng = self.rng
        by_text = {d.diagnosis_text.strip().lower(): d for d in diagnoses}
        truth = set()

        crown = by_text.get('коронка')
        post = by_text.get('штифт')
        implant = by_text.get('имплант')
        crowned = []
        if crown:
            crowned = rng.sample(TEETH, rng.choice((0, 1, 2, 2, 3, 4, 6, 10)))
            truth |= {(crown.pk, t) for t in crowned}
        if post and crowned:
            truth |= {(post.pk, t) for t in crowned if rng.random() < 0.35}
        if implant:
            free = [t for t in TEETH if t not in crowned]
            truth |= {(implant.pk, t) for t in rng.sample(free, rng.choice((0, 0, 0, 1, 1, 2)))}

        known = {d.pk for d in (crown, post, implant) if d}
        for diagnosis in diagnoses:
            if diagnosis.pk in known:
                continue
            # Прочие диагнозы (кариес, пульпит...) — редкие, на 0–3 зубах.
            amount = rng.choice((0, 0, 1, 1, 2, 3))
            truth |= {(diagnosis.pk, t) for t in rng.sample(TEETH, amount)}

        if not truth:
            # Пустая матрица выглядит как «не заполнено» — хотя бы одна отметка.
            first = crown or diagnoses[0]
            truth.add((first.pk, rng.choice(TEETH)))
        return truth

    def expert_view(self, truth, diagnoses):
        """Взгляд эксперта: итог с редкими пропусками и лишними отметками."""
        view = set(truth)
        for cell in truth:
            if self.rng.random() < self.disagreement:
                view.discard(cell)
        if self.rng.random() < self.disagreement * 4:
            view.add((self.rng.choice(diagnoses).pk, self.rng.choice(TEETH)))
        return view or set(truth)

    def fill_matrix(self, stage_study, diagnoses, experts, when):
        marks_qs = self.Mark.objects.filter(stage_study=stage_study)
        final_qs = self.Final.objects.filter(stage_study=stage_study) if self.Final else None

        if self.force:
            marks_qs.delete()
            self.History.objects.filter(stage_study=stage_study).delete()
            if final_qs is not None:
                final_qs.delete()

        truth = self.truth_for(diagnoses)
        diag_by_pk = {d.pk: d for d in diagnoses}
        filled_experts = set(marks_qs.values_list('expert_id', flat=True))

        marks, history = [], []
        for e_index, expert in enumerate(experts):
            if expert.pk in filled_experts:
                continue
            moment = when + timedelta(days=1, hours=e_index * 3)
            for d_pk, tooth in sorted(self.expert_view(truth, diagnoses)):
                common = dict(stage_study=stage_study, diagnosis=diag_by_pk[d_pk],
                              tooth_number=tooth, expert=expert, is_present=True)
                marks.append(self.Mark(**common))
                history.append(self.History(**common, action='CREATE', created_at=moment))
                moment += timedelta(seconds=self.rng.randint(3, 40))

        with manual_timestamps(self.History):
            self.Mark.objects.bulk_create(marks)
            self.History.objects.bulk_create(history)

        final_count = 0
        if final_qs is not None and not final_qs.exists():
            author_field = user_fk_name(self.Final)
            extra = {author_field: self.final_author} if author_field else {}
            has_present = 'is_present' in model_fields(self.Final)
            final_rows = []
            for d_pk, tooth in sorted(truth):
                row = dict(stage_study=stage_study, diagnosis=diag_by_pk[d_pk],
                           tooth_number=tooth, **extra)
                if has_present:
                    row['is_present'] = True
                final_rows.append(self.Final(**row))
            self.Final.objects.bulk_create(final_rows)
            final_count = len(final_rows)

        return len(marks), final_count