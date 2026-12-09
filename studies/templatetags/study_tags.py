from django import template

register = template.Library()


@register.filter
def get_item(dictionary, key):
    """
    Возвращает значение из словаря по ключу.
    Используется в матрице: row.checked|get_item:tooth
    Возвращает False если ключ не найден или произошла ошибка.
    """
    try:
        return key in dictionary
    except TypeError:
        return False