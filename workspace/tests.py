"""Тесты рабочего пространства.

Запуск: python manage.py test workspace
"""

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from diagnoses.models import Diagnosis
from studies.models import Stage, StageStudy, StageStudyFile, Study, TagGroup

User = get_user_model()


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.annotator = User.objects.create_user(
            'ann', password='Pass-12345', role='ANNOTATOR', first_name='Анна', last_name='Разметчикова')
        cls.annotator2 = User.objects.create_user('ann2', password='Pass-12345', role='ANNOTATOR')
        cls.expert = User.objects.create_user('exp', password='Pass-12345', role='EXPERT')
        cls.manager = User.objects.create_user('mgr', password='Pass-12345', role='ADMIN')
        cls.root = User.objects.create_superuser('root', password='Pass-12345')

        cls.stage = Stage.objects.create(name='Этап 2', order=2)
        cls.study = Study.objects.create(title='Пациент А')
        cls.task = StageStudy.objects.create(stage=cls.stage, study=cls.study)

    def make_file(self, annotator, task=None, status='UPLOADED'):
        return StageStudyFile.objects.create(
            stage_study=task or self.task, annotator=annotator, status=status,
            file=SimpleUploadedFile('Segmentation.seg.nrrd', b'x'))


class LoginAndNavigationTests(Base):

    def test_anonymous_goes_to_login(self):
        response = self.client.get(reverse('home'))
        self.assertRedirects(response, f"{reverse('login')}?next=/", fetch_redirect_response=False)

    def test_login_page_renders_and_logs_in(self):
        self.assertContains(self.client.get(reverse('login')), 'Войти')
        response = self.client.post(reverse('login'), {'username': 'ann', 'password': 'Pass-12345'})
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get(reverse('home')), 'Анна')

    def test_wrong_password_shows_error(self):
        response = self.client.post(reverse('login'), {'username': 'ann', 'password': 'nope'})
        self.assertContains(response, 'Неверный логин или пароль')

    def test_logout_is_post(self):
        self.client.force_login(self.annotator)
        response = self.client.post(reverse('logout'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(reverse('home')).status_code, 302)

    def test_menu_depends_on_role(self):
        cases = (
            (self.annotator, [], [reverse('manage_index'), reverse('review_queue'), '/admin/']),
            (self.expert, [reverse('review_queue')], [reverse('manage_index'), '/admin/']),
            (self.manager, [reverse('review_queue'), reverse('manage_index')], ['/admin/']),
            (self.root, [reverse('manage_index'), '/admin/'], []),
        )
        for user, present, absent in cases:
            with self.subTest(user=user.username):
                self.client.force_login(user)
                html = self.client.get(reverse('home')).content.decode()
                for url in [reverse('stage_list'), reverse('profile'), reverse('logout')] + present:
                    self.assertIn(f'"{url}', html)
                for url in absent:
                    self.assertNotIn(f'href="{url}"', html)

    def test_every_role_can_open_main_pages(self):
        urls = [reverse('home'), reverse('profile'), reverse('password_change'),
                reverse('stage_list'), reverse('study_list', args=[self.stage.pk]),
                reverse('study_detail', args=[self.stage.pk, self.task.pk])]
        for user in (self.annotator, self.expert, self.manager, self.root):
            self.client.force_login(user)
            for url in urls:
                with self.subTest(user=user.username, url=url):
                    self.assertEqual(self.client.get(url).status_code, 200)

    def test_profile_update(self):
        self.client.force_login(self.annotator)
        self.client.post(reverse('profile'), {'first_name': 'Аня', 'last_name': 'Р', 'email': 'a@x.ru'})
        self.annotator.refresh_from_db()
        self.assertEqual(self.annotator.first_name, 'Аня')


class AccessTests(Base):

    def test_manage_closed_for_annotator_and_expert(self):
        for user in (self.annotator, self.expert):
            self.client.force_login(user)
            for name in ('manage_index', 'manage_users', 'manage_stages',
                         'manage_studies', 'manage_diagnoses'):
                with self.subTest(user=user.username, page=name):
                    self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_review_closed_for_annotator(self):
        self.client.force_login(self.annotator)
        self.assertEqual(self.client.get(reverse('review_queue')).status_code, 403)

    def test_manage_pages_open_for_manager(self):
        self.client.force_login(self.manager)
        dx_group = TagGroup.objects.create(name='Импланты')
        dx = Diagnosis.objects.create(stage=self.stage, tag_group=dx_group, diagnosis_text='Кариес')
        urls = [
            reverse('manage_index'), reverse('manage_users'), reverse('manage_user_create'),
            reverse('manage_user_edit', args=[self.annotator.pk]),
            reverse('manage_user_password', args=[self.annotator.pk]),
            reverse('manage_stages'), reverse('manage_stage_create'),
            reverse('manage_stage_tasks', args=[self.stage.pk]),
            reverse('manage_stage_edit', args=[self.stage.pk]),
            reverse('manage_stage_delete', args=[self.stage.pk]),
            reverse('manage_stage_add_studies', args=[self.stage.pk]),
            reverse('manage_task_edit', args=[self.task.pk]),
            reverse('manage_task_delete', args=[self.task.pk]),
            reverse('manage_studies'), reverse('manage_study_create'),
            reverse('manage_study_edit', args=[self.study.pk]),
            reverse('manage_study_delete', args=[self.study.pk]),
            reverse('manage_diagnoses'), reverse('manage_diagnosis_create'),
            reverse('manage_diagnosis_edit', args=[dx.pk]),
            reverse('manage_diagnosis_delete', args=[dx.pk]),
            reverse('manage_taggroup_create'),
            reverse('manage_taggroup_edit', args=[dx_group.pk]),
            reverse('manage_taggroup_delete', args=[dx_group.pk]),
            reverse('review_queue'),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_manager_cannot_touch_superuser(self):
        self.client.force_login(self.manager)
        for name in ('manage_user_edit', 'manage_user_password'):
            self.assertEqual(self.client.get(reverse(name, args=[self.root.pk])).status_code, 403)

    def test_manager_cannot_lock_himself_out(self):
        self.client.force_login(self.manager)
        self.client.post(reverse('manage_user_edit', args=[self.manager.pk]), {
            'last_name': 'Новая', 'first_name': '', 'email': '', 'role': 'ANNOTATOR'})
        self.manager.refresh_from_db()
        self.assertEqual(self.manager.role, 'ADMIN')
        self.assertTrue(self.manager.is_active)
        self.assertEqual(self.manager.last_name, 'Новая')


class ManageTests(Base):

    def setUp(self):
        self.client.force_login(self.manager)

    def test_create_user_and_user_can_log_in(self):
        response = self.client.post(reverse('manage_user_create'), {
            'username': 'newbie', 'last_name': 'Иванов', 'first_name': 'Иван', 'email': '',
            'role': 'EXPERT', 'password1': 'Strong-pass-123', 'password2': 'Strong-pass-123'})
        self.assertRedirects(response, reverse('manage_users'))
        self.client.logout()
        self.assertTrue(self.client.login(username='newbie', password='Strong-pass-123'))
        self.assertEqual(User.objects.get(username='newbie').role, 'EXPERT')

    def test_deactivate_and_reset_password(self):
        url = reverse('manage_user_edit', args=[self.annotator2.pk])
        self.client.post(url, {'last_name': '', 'first_name': '', 'email': '', 'role': 'ANNOTATOR'})
        self.annotator2.refresh_from_db()
        self.assertFalse(self.annotator2.is_active)

        self.client.post(reverse('manage_user_password', args=[self.annotator.pk]), {
            'new_password1': 'Another-pass-777', 'new_password2': 'Another-pass-777'})
        self.annotator.refresh_from_db()
        self.assertTrue(self.annotator.check_password('Another-pass-777'))

    def test_create_stage_then_add_studies(self):
        other = Study.objects.create(title='Пациент Б')
        response = self.client.post(reverse('manage_stage_create'), {'name': 'Этап 3', 'order': 3})
        stage = Stage.objects.get(name='Этап 3')
        self.assertRedirects(response, reverse('manage_stage_add_studies', args=[stage.pk]))

        self.client.post(reverse('manage_stage_add_studies', args=[stage.pk]),
                         {'studies': [self.study.pk, other.pk]})
        self.assertEqual(StageStudy.objects.filter(stage=stage).count(), 2)

        # Повтор не плодит дублей.
        self.client.post(reverse('manage_studies_to_stage'),
                         {'stage': stage.pk, 'studies': [self.study.pk]})
        self.assertEqual(StageStudy.objects.filter(stage=stage).count(), 2)

    @override_settings(MEDIA_ROOT='/tmp/workspace-tests-media')
    def test_create_study_with_file_and_stages(self):
        response = self.client.post(reverse('manage_study_create'), {
            'title': 'Пациент В',
            'source_file': SimpleUploadedFile('scan.zip', b'PK'),
            'stages': [self.stage.pk],
        })
        self.assertRedirects(response, reverse('manage_studies'))
        study = Study.objects.get(title='Пациент В')
        self.assertTrue(study.source_file)
        self.assertTrue(StageStudy.objects.filter(stage=self.stage, study=study).exists())

    def test_diagnosis_crud(self):
        group = TagGroup.objects.create(name='Коронки')
        self.client.post(reverse('manage_diagnosis_create'), {
            'stage': self.stage.pk, 'tag_group': group.pk, 'diagnosis_text': 'Коронка'})
        dx = Diagnosis.objects.get(diagnosis_text='Коронка')
        self.client.post(reverse('manage_diagnosis_delete', args=[dx.pk]))
        self.assertFalse(Diagnosis.objects.filter(pk=dx.pk).exists())

    def test_delete_empty_stage(self):
        empty = Stage.objects.create(name='Пустой этап', order=99)
        response = self.client.post(reverse('manage_stage_delete', args=[empty.pk]))
        self.assertRedirects(response, reverse('manage_stages'))
        self.assertFalse(Stage.objects.filter(pk=empty.pk).exists())

    def test_delete_stage_with_tasks_keeps_studies(self):
        """Этап с задачами: либо удаляется каскадом, либо защищён.

        Зависит от on_delete у StageStudy.stage. В обоих случаях снимки
        не трогаются, а при защите страница объясняет, почему нельзя.
        """
        url = reverse('manage_stage_delete', args=[self.stage.pk])
        page = self.client.get(url)
        protected = 'Удалить нельзя' in page.content.decode()

        self.client.post(url)
        self.assertEqual(Stage.objects.filter(pk=self.stage.pk).exists(), protected)
        self.assertTrue(Study.objects.filter(pk=self.study.pk).exists())


class ReviewTests(Base):

    def setUp(self):
        self.task.status = 'UNDER_REVIEW'
        self.task.save(update_fields=['status'])
        self.client.force_login(self.expert)

    def review(self, f, decision, comment=''):
        return self.client.post(reverse('review_file', args=[f.pk]),
                                {'decision': decision, 'comment': comment})

    def test_queue_lists_uploaded_files(self):
        self.make_file(self.annotator)
        self.assertContains(self.client.get(reverse('review_queue')), 'Пациент А')

    def test_accept_all_files_approves_task(self):
        f1, f2 = self.make_file(self.annotator), self.make_file(self.annotator2)
        self.review(f1, 'accept')
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'UNDER_REVIEW')
        self.review(f2, 'accept')
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, 'APPROVED')

    def test_reject_needs_comment_and_returns_task_to_work(self):
        f = self.make_file(self.annotator)
        self.review(f, 'reject')
        f.refresh_from_db()
        self.assertEqual(f.status, 'UPLOADED')

        self.review(f, 'reject', 'Зуб 36 не размечен')
        f.refresh_from_db()
        self.task.refresh_from_db()
        self.assertEqual(f.status, 'REJECTED')
        self.assertEqual(f.review_comment, 'Зуб 36 не размечен')
        self.assertEqual(self.task.status, 'IN_PROGRESS')

        # Разметчик видит это на главной.
        self.client.force_login(self.annotator)
        self.assertContains(self.client.get(reverse('home')), 'Зуб 36 не размечен')

    def test_annotator_cannot_review(self):
        f = self.make_file(self.annotator)
        self.client.force_login(self.annotator)
        self.assertEqual(self.review(f, 'accept').status_code, 403)

    def test_get_not_allowed(self):
        f = self.make_file(self.annotator)
        self.assertEqual(self.client.get(reverse('review_file', args=[f.pk])).status_code, 405)


class DetailPageReviewTests(Base):

    def test_expert_reviews_from_task_page_and_returns_there(self):
        f = self.make_file(self.annotator)
        self.client.force_login(self.expert)
        detail = reverse('study_detail', args=[self.stage.pk, self.task.pk])
        self.assertContains(self.client.get(detail), reverse('review_file', args=[f.pk]))

        response = self.client.post(reverse('review_file', args=[f.pk]), {
            'decision': 'accept', 'comment': '', 'next': detail + '#annotator-files'})
        self.assertRedirects(response, detail + '#annotator-files', fetch_redirect_response=False)
        f.refresh_from_db()
        self.assertEqual(f.status, 'ACCEPTED')

    def test_annotator_sees_rework_comment_on_task_page(self):
        self.make_file(self.annotator, status='REJECTED').__class__.objects.update(
            review_comment='Граница импланта на 36')
        self.client.force_login(self.annotator)
        response = self.client.get(reverse('study_detail', args=[self.stage.pk, self.task.pk]))
        self.assertContains(response, 'вернул разметку на доработку')
        self.assertContains(response, 'Граница импланта на 36')
        self.assertNotContains(response, 'name="decision"')