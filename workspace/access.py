"""Кто что может в рабочем пространстве.

Роли сравниваются строками, а не через `User.Roles.X`, намеренно:
во view'ах `studies` встречается роль HEAD_EXPERT (находка D-6), которой
может не быть в `User.Roles`. Обращение к несуществующему атрибуту
перечисления уронило бы импорт, а строка просто ни с кем не совпадёт.

Системный администратор (`is_superuser`) проходит любую проверку:
createsuperuser создаёт пользователя с ролью по умолчанию (ANNOTATOR),
и без этого правила он не попал бы в раздел «Управление».
"""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

MANAGER_ROLES = frozenset({'ADMIN'})
REVIEWER_ROLES = frozenset({'ADMIN', 'EXPERT', 'HEAD_EXPERT'})
ANNOTATOR_ROLES = frozenset({'ANNOTATOR'})


def role_of(user) -> str | None:
    """Возвращает роль пользователя или None для анонима."""
    return getattr(user, 'role', None)


def is_manager(user) -> bool:
    """Ведёт справочники: пользователи, этапы, снимки, задачи, диагнозы."""
    if not user.is_authenticated:
        return False
    return user.is_superuser or role_of(user) in MANAGER_ROLES


def is_reviewer(user) -> bool:
    """Проверяет файлы разметчиков и видит чужую работу."""
    if not user.is_authenticated:
        return False
    return user.is_superuser or role_of(user) in REVIEWER_ROLES


def is_annotator(user) -> bool:
    """Загружает файлы разметки."""
    return user.is_authenticated and role_of(user) in ANNOTATOR_ROLES


def _require(check, message):
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if not check(request.user):
                raise PermissionDenied(message)
            return view_func(request, *args, **kwargs)

        # login_required снаружи: анониму — форма входа, а не 403.
        return login_required(wrapper)

    return decorator


manager_required = _require(
    is_manager, 'Раздел доступен только администратору проекта.')
reviewer_required = _require(
    is_reviewer, 'Раздел доступен экспертам и администратору.')
