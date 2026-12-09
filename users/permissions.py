"""Проверки прав доступа по ролям пользователя.

Раньше этот декоратор лежал без дела, а по view'ам были размазаны строковые
сравнения вида `request.user.role != "ANNOTATOR"`. Опечатка в такой строке
не вызывает ошибки — она молча открывает или закрывает доступ.

Использование:

    from users.permissions import role_required
    from users.models import User

    @login_required
    @role_required(User.Roles.ANNOTATOR)
    def upload_file(request, stage_pk, pk):
        ...

Для POST-эндпоинтов, которые отвечают JSON (toggle_mark и подобные),
нужен флаг `as_json=True` — иначе фронтенд получит HTML вместо ответа:

    @login_required
    @role_required(User.Roles.EXPERT, as_json=True)
    def toggle_mark(request, stage_pk, pk):
        ...
"""

from functools import wraps

from django.core.exceptions import PermissionDenied
from django.http import JsonResponse

from .models import User


def role_required(*allowed_roles, as_json: bool = False):
    """Пропускает во view только пользователей с одной из указанных ролей.

    Аргументы:
        *allowed_roles: Разрешённые роли. Принимаются значения `User.Roles`
            или эквивалентные им строки.
        as_json: Если True, при отказе возвращается JSON с кодом 403,
            а не HTML-страница ошибки. Нужно для AJAX-эндпоинтов.

    Возвращает:
        Декоратор для view-функции.

    Исключения:
        ValueError: Если передана роль, которой нет в `User.Roles`.
            Ошибка возникает при импорте модуля, а не при запросе, —
            опечатка в имени роли обнаруживается сразу.
    """
    valid_roles = {str(choice) for choice in User.Roles.values}
    allowed = {str(role) for role in allowed_roles}

    unknown = allowed - valid_roles
    if unknown:
        raise ValueError(
            f'Неизвестные роли: {sorted(unknown)}. '
            f'Допустимые: {sorted(valid_roles)}.')

    def decorator(view_func):
        # Без @wraps view теряет имя и докстринг, из-за чего ломаются
        # reverse(), декораторы поверх и сообщения в трейсбеках.
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            user = request.user

            if not user.is_authenticated:
                if as_json:
                    return JsonResponse(
                        {'ok': False, 'error': 'Требуется вход'}, status=401)
                raise PermissionDenied('Требуется вход.')

            if getattr(user, 'role', None) not in allowed:
                if as_json:
                    return JsonResponse(
                        {'ok': False, 'error': 'Недостаточно прав'}, status=403)
                raise PermissionDenied(
                    'Недостаточно прав для этого действия.')

            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator


def is_reviewer(user) -> bool:
    """Проверяет, может ли пользователь проверять чужую разметку."""
    return getattr(user, 'role', None) in {User.Roles.EXPERT, User.Roles.ADMIN}
