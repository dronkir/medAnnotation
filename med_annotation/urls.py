"""URL configuration for med_annotation project."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    # Django admin остаётся только для системного администратора.
    path('admin/', admin.site.urls),
    # Вход, выход, смена пароля: шаблоны в templates/registration/.
    path('accounts/', include('django.contrib.auth.urls')),
    path('studies/', include('studies.urls')),
    path('dashboard/', include('dashboard.urls')),
    # Главная, «Проверка», «Управление», профиль.
    path('', include('workspace.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
