"""Мелкие помощники для view рабочего пространства."""

from django.contrib.admin.utils import NestedObjects
from django.core.paginator import Paginator
from django.db import DEFAULT_DB_ALIAS
from django.utils.http import url_has_allowed_host_and_scheme


def paginate(request, queryset, per_page=50):
    """Страница выборки + строка GET без `page` для ссылок пагинации."""
    page = Paginator(queryset, per_page).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    return page, params.urlencode()


def safe_next(request, fallback):
    """URL из ?next= / POST next, если он ведёт на этот же сайт."""
    target = request.POST.get('next') or request.GET.get('next')
    if target and url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()},
            require_https=request.is_secure()):
        return target
    return fallback


def deletion_summary(obj):
    """Что ещё удалится вместе с объектом и что удалению мешает.

    Возвращает:
        (summary, protected): summary — список (подпись, количество)
        для каскадно удаляемых объектов, кроме самого obj;
        protected — объекты, на которые стоит PROTECT/RESTRICT.
    """
    collector = NestedObjects(using=DEFAULT_DB_ALIAS)
    collector.collect([obj])
    summary = []
    for model, objs in collector.model_objs.items():
        count = len(objs)
        if model is type(obj):
            count -= 1
        if count > 0:
            summary.append((str(model._meta.verbose_name_plural), count))
    return summary, list(collector.protected)


def model_has_field(model, name):
    try:
        model._meta.get_field(name)
    except Exception:  # noqa: BLE001 — FieldDoesNotExist и родня
        return False
    return True
