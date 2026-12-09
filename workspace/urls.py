from django.urls import path

from . import views, views_manage as m, views_review

urlpatterns = [
    path('', views.home, name='home'),
    path('profile/', views.profile, name='profile'),

    path('review/', views_review.review_queue, name='review_queue'),
    path('review/file/<int:pk>/', views_review.review_file, name='review_file'),

    path('manage/', m.manage_index, name='manage_index'),

    path('manage/users/', m.user_list, name='manage_users'),
    path('manage/users/new/', m.user_create, name='manage_user_create'),
    path('manage/users/<int:pk>/', m.user_edit, name='manage_user_edit'),
    path('manage/users/<int:pk>/password/', m.user_password, name='manage_user_password'),

    path('manage/stages/', m.stage_list, name='manage_stages'),
    path('manage/stages/new/', m.stage_create, name='manage_stage_create'),
    path('manage/stages/<int:pk>/', m.stage_tasks, name='manage_stage_tasks'),
    path('manage/stages/<int:pk>/edit/', m.stage_edit, name='manage_stage_edit'),
    path('manage/stages/<int:pk>/delete/', m.stage_delete, name='manage_stage_delete'),
    path('manage/stages/<int:pk>/add/', m.stage_add_studies, name='manage_stage_add_studies'),
    path('manage/tasks/<int:pk>/', m.task_edit, name='manage_task_edit'),
    path('manage/tasks/<int:pk>/delete/', m.task_delete, name='manage_task_delete'),

    path('manage/studies/', m.study_list, name='manage_studies'),
    path('manage/studies/new/', m.study_create, name='manage_study_create'),
    path('manage/studies/to-stage/', m.study_add_to_stage, name='manage_studies_to_stage'),
    path('manage/studies/<int:pk>/', m.study_edit, name='manage_study_edit'),
    path('manage/studies/<int:pk>/delete/', m.study_delete, name='manage_study_delete'),

    path('manage/diagnoses/', m.diagnosis_list, name='manage_diagnoses'),
    path('manage/diagnoses/new/', m.diagnosis_create, name='manage_diagnosis_create'),
    path('manage/diagnoses/<int:pk>/', m.diagnosis_edit, name='manage_diagnosis_edit'),
    path('manage/diagnoses/<int:pk>/delete/', m.diagnosis_delete, name='manage_diagnosis_delete'),
    path('manage/groups/new/', m.taggroup_create, name='manage_taggroup_create'),
    path('manage/groups/<int:pk>/', m.taggroup_edit, name='manage_taggroup_edit'),
    path('manage/groups/<int:pk>/delete/', m.taggroup_delete, name='manage_taggroup_delete'),
]
