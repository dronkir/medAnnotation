from django.urls import path

from .views import (
    stage_list,
    study_list,
    study_detail,
    take_study,
    upload_file,
    finish_annotation,
    annotation_matrix,
    toggle_mark,
    toggle_final_mark,
    mark_history,
    matrix_final,
    download_file,
    download_source,
)
from .views_export import export_page, export_download

urlpatterns = [
    path("", stage_list, name="stage_list"),

    # Массовая выгрузка: страница фильтров и сборка архива.
    # Стоит выше маршрутов с <int:stage_pk>, чтобы "export" не пытался
    # разобраться как номер этапа.
    path("export/", export_page, name="export_page"),
    path("export/download/", export_download, name="export_download"),

    # Скачивание файлов с проверкой прав: сам файл отдаёт nginx.
    # Тоже выше <int:stage_pk>, по той же причине.
    path("file/<int:pk>/download/", download_file, name="download_file"),
    path("source/<int:pk>/download/", download_source, name="download_source"),

    path("<int:stage_pk>/", study_list, name="study_list"),
    path("<int:stage_pk>/<int:pk>/", study_detail, name="study_detail"),
    path("<int:stage_pk>/<int:pk>/take/", take_study, name="take_study"),
    path("<int:stage_pk>/<int:pk>/upload/", upload_file, name="upload_file"),
    path("<int:stage_pk>/<int:pk>/finish/", finish_annotation, name="finish_annotation"),
    path("<int:stage_pk>/<int:pk>/matrix/", annotation_matrix, name="matrix"),
    path("<int:stage_pk>/<int:pk>/toggle-mark/", toggle_mark, name="toggle_mark"),
    path("<int:stage_pk>/<int:pk>/toggle-final-mark/", toggle_final_mark, name="toggle_final_mark"),
    path("<int:stage_pk>/<int:pk>/history/", mark_history, name="mark_history"),
    path("<int:stage_pk>/<int:pk>/matrix/final/", matrix_final, name="matrix_final"),
]