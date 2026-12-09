"""Формы раздела «Управление».

Формы для моделей `studies` и `diagnoses` собираются через
`modelform_factory(..., fields='__all__')`, а не со списком полей.
Так форма сама подхватывает поля, которые есть в модели на сервере
(например, описание этапа или назначенного разметчика), и не ломается,
если какого-то поля нет. Нередактируемые поля (auto_now_add и т.п.)
Django исключает сам.
"""

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.forms import modelform_factory

from diagnoses.models import Diagnosis
from studies.models import Stage, StageStudy, Study, TagGroup

User = get_user_model()


class StyledFormMixin:
    """Проставляет виджетам классы из base.html."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs.setdefault('class', 'form-check')
            elif isinstance(widget, (forms.CheckboxSelectMultiple, forms.RadioSelect)):
                pass  # обёртку .form-choices рисует workspace/_field.html
            else:
                css = widget.attrs.get('class', '')
                widget.attrs['class'] = f'{css} form-input'.strip()
            if isinstance(field, forms.DateField) and not isinstance(field, forms.DateTimeField):
                widget.input_type = 'date'
            if isinstance(widget, forms.Textarea):
                widget.attrs.setdefault('rows', 3)


class StyledModelForm(StyledFormMixin, forms.ModelForm):
    pass


# ── Пользователи ──────────────────────────────────────────────────────────────

class UserCreateForm(StyledFormMixin, UserCreationForm):
    class Meta:
        model = User
        fields = ('username', 'last_name', 'first_name', 'email', 'role')
        labels = {'username': 'Логин'}
        help_texts = {'username': 'Латиница, цифры и символы @ . + - _'}


class UserEditForm(StyledModelForm):
    class Meta:
        model = User
        fields = ('last_name', 'first_name', 'email', 'role', 'is_active')
        labels = {'is_active': 'Может входить в систему'}
        help_texts = {
            'is_active': 'Снимите галочку вместо удаления: работа человека '
                         'в истории сохранится, а войти он не сможет.',
        }


class UserPasswordForm(StyledFormMixin, SetPasswordForm):
    pass


class ProfileForm(StyledModelForm):
    class Meta:
        model = User
        fields = ('last_name', 'first_name', 'email')


# ── Справочники ───────────────────────────────────────────────────────────────

StageForm = modelform_factory(Stage, form=StyledModelForm, fields='__all__')
TagGroupForm = modelform_factory(TagGroup, form=StyledModelForm, fields='__all__')
DiagnosisForm = modelform_factory(Diagnosis, form=StyledModelForm, fields='__all__')

# Этап и снимок у задачи не меняются: задача и есть их пара.
TaskForm = modelform_factory(
    StageStudy, form=StyledModelForm, exclude=('stage', 'study'))


class StudyForm(modelform_factory(Study, form=StyledModelForm, fields='__all__')):
    """Снимок + сразу поставить его в этапы — одним действием."""

    stages = forms.ModelMultipleChoiceField(
        label='Добавить в этапы',
        queryset=Stage.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text='Для каждого отмеченного этапа будет создана задача.',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            # У существующего снимка показываем только этапы, где его ещё нет.
            taken = StageStudy.objects.filter(
                study=self.instance).values_list('stage_id', flat=True)
            self.fields['stages'].queryset = Stage.objects.exclude(pk__in=taken)
            self.fields['stages'].label = 'Добавить ещё в этапы'


class AddToStageForm(forms.Form):
    """Массовое добавление выбранных снимков в этап."""

    stage = forms.ModelChoiceField(
        label='Этап', queryset=Stage.objects.all(), empty_label='Выберите этап')
    studies = forms.ModelMultipleChoiceField(queryset=Study.objects.all())


class ReviewForm(forms.Form):
    ACCEPT = 'accept'
    REJECT = 'reject'

    decision = forms.ChoiceField(choices=((ACCEPT, 'Принять'), (REJECT, 'Отклонить')))
    comment = forms.CharField(required=False, max_length=2000)

    def clean(self):
        data = super().clean()
        if data.get('decision') == self.REJECT and not (data.get('comment') or '').strip():
            raise forms.ValidationError(
                'Напишите, что исправить: без комментария разметчик не поймёт причину.')
        return data
