from django.apps import AppConfig


class WorkspaceConfig(AppConfig):
    """Рабочее пространство: главная, проверка разметки, управление.

    Своих моделей нет — приложение работает поверх `users`, `studies`
    и `diagnoses`. Его задача — убрать походы в /admin/ для всех,
    кроме системного администратора (superuser).
    """

    name = 'workspace'
    verbose_name = 'Рабочее пространство'
