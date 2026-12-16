"""Конфигурация пайплайна.

Пути к данным берутся из переменных окружения, а не из кода: раньше здесь
лежали абсолютные пути одного разработчика, и запустить пайплайн на другой
машине можно было только отредактировав этот файл (после чего чужие пути
неизбежно приезжали обратно в репозиторий).

Порядок поиска значения:
1. переменная окружения;
2. файл `.env` в корне репозитория, затем рядом с этим файлом
   (см. `.env.example`);
3. пусто — тогда скрипт скажет, чего не хватает, до начала расчётов.

Тот же `.env` в корне репозитория читает и `med_annotation/settings.py`,
так что конфигурация у пайплайна и у веб-приложения общая.

Настоящие константы (имена файлов, словарь цветов, флаги) остаются здесь.
"""

import os
from pathlib import Path

# Директория пайплайна и корень репозитория.
PIPELINE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PIPELINE_ROOT.parent


def _find_env_file() -> Path | None:
    """Ищет файл `.env`: сначала в корне репозитория, затем в папке пайплайна."""
    for candidate in (REPO_ROOT / '.env', PIPELINE_ROOT / '.env'):
        if candidate.is_file():
            return candidate
    return None


ENV_FILEPATH = _find_env_file()


def _load_env_file(filepath: Path | None) -> dict:
    """Читает простой `.env` файл в словарь.

    Поддерживается формат `КЛЮЧ=значение`, строки-комментарии с `#`
    и необязательные кавычки вокруг значения. Отдельная зависимость
    (python-dotenv) ради пятнадцати строк не нужна.

    Аргументы:
        filepath: Путь к файлу `.env`.

    Возвращает:
        Словарь с парами `ключ - значение`. Пустой словарь, если файла нет.
    """
    values = dict()
    if (filepath is None) or (not filepath.is_file()):
        return values

    for line in filepath.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if (not line) or line.startswith('#') or ('=' not in line):
            continue
        key, _, value = line.partition('=')
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        values[key.strip()] = value

    return values


_ENV_FILE_VALUES = _load_env_file(ENV_FILEPATH)


def _get_path(name: str, default: str = '') -> str:
    """Возвращает путь из окружения или из `.env`.

    Аргументы:
        name: Имя переменной окружения.
        default: Значение, если переменная нигде не задана.

    Возвращает:
        Строку с путём (может быть пустой).
    """
    return os.environ.get(name, _ENV_FILE_VALUES.get(name, default)).strip()


# Пути к директориям.
DICOM_PARENT_DIRPATH = _get_path('DICOM_PARENT_DIRPATH')
NRRD_PARENT_DIRPATH = _get_path('NRRD_PARENT_DIRPATH')
IMG3D_PARENT_DIRPATH = _get_path('IMG3D_PARENT_DIRPATH')
SEG3D_PARENT_DIRPATH = _get_path('SEG3D_PARENT_DIRPATH')
SEG3D_TEETH_DIRPATH = _get_path('SEG3D_TEETH_DIRPATH')
REPORTS_DIRPATH = _get_path('REPORTS_DIRPATH')
ANSWERS_DIRPATH = _get_path('ANSWERS_DIRPATH')

# Пути к файлам.
IMG_REGISTRY_FILEPATH = _get_path('IMG_REGISTRY_FILEPATH')
MAPPING_FILEPATH = _get_path('MAPPING_FILEPATH')


# Разные константы.
CORRECT_XY_SLICES_IN_IMG3D = False
IMG3D_FILENAME = 'img3d_0000.nii.gz'
SEG3D_FILENAME = 'seg3d_filled.nii.gz'

# Имя листа с реестром снимков и лист с маппингом названий сегментов.
IMG_REGISTRY_SHEET_NAME = 'Все снимки по второму этапу'
MAPPING_SHEET_NAME = 'EN_to_RU'

# Директория усреднённых разметок 1-го этапа (1-я пачка данных)
# и директория поразметчиковых разметок (2-я пачка).
TEETH_AVERAGED_DIRNAME = 'part_1_averaged'
TEETH_PER_MARKER_DIRNAME = 'part_2'

# Разметчик, чьи разметки зубов берутся, если своих у разметчика нет.
FALLBACK_MARKER_ID = 'Анастасия'

# Соответствие цвета сегмента в 3D Slicer его имени.
# Ключ — кортеж каналов RGB в диапазоне 0..255. Раньше ключом была строка
# `str([30, 144, 255])`, то есть сравнение зависело от форматирования repr().
SEG_COLOR_TO_SEG_NAME = {
    (30, 144, 255): 'implant',
    (250, 128, 114): 'koronka',
    # (0, 204, 0): 'vkladka',
    (0, 204, 0): 'shtift',    # вкладку считаем штифтом
    (51, 51, 255): 'shtift'}

# Исходное имя сегмента сохраняем отдельно, чтобы решение
# «вкладка = штифт» можно было пересмотреть без переразметки.
SEG_COLOR_TO_ORIGINAL_SEG_NAME = {
    (30, 144, 255): 'implant',
    (250, 128, 114): 'koronka',
    (0, 204, 0): 'vkladka',
    (51, 51, 255): 'shtift'}


# Какие переменные нужны каждому скрипту.
REQUIRED_PATHS = {
    '1_file_converter': [
        'DICOM_PARENT_DIRPATH',
        'NRRD_PARENT_DIRPATH',
        'IMG3D_PARENT_DIRPATH',
        'SEG3D_PARENT_DIRPATH',
        'REPORTS_DIRPATH'],
    '2_calc_intersections': [
        'SEG3D_PARENT_DIRPATH',
        'SEG3D_TEETH_DIRPATH',
        'REPORTS_DIRPATH',
        'ANSWERS_DIRPATH',
        'IMG_REGISTRY_FILEPATH',
        'MAPPING_FILEPATH'],
    # Тот же скрипт с флагом --no-answers: таблицы врачей не нужны.
    '2_calc_intersections_no_answers': [
        'SEG3D_PARENT_DIRPATH',
        'SEG3D_TEETH_DIRPATH',
        'REPORTS_DIRPATH'],
    '3_analyze_annotations': [
        'SEG3D_PARENT_DIRPATH',
        'REPORTS_DIRPATH'],
    '4_analyze_consistency': [
        'SEG3D_PARENT_DIRPATH',
        'REPORTS_DIRPATH'],
}


def validate_config(script_name: str, check_exists: bool = True) -> None:
    """Проверяет, что нужные скрипту пути заданы и существуют.

    Вызывается в начале работы скрипта, чтобы опечатка в конфиге всплывала
    сразу, а не через несколько часов расчётов на записи отчёта.

    Аргументы:
        script_name: Ключ из `REQUIRED_PATHS`.
        check_exists: Проверять ли существование директорий и файлов.
            Директории для результатов (`*_PARENT_DIRPATH` для обработанных
            данных и `REPORTS_DIRPATH`) не проверяются: они создаются на месте.

    Возвращает:
        None.

    Исключения:
        ValueError: Если какая-то переменная не задана или путь не существует.
    """
    created_by_scripts = {
        'IMG3D_PARENT_DIRPATH',
        'SEG3D_PARENT_DIRPATH',
        'REPORTS_DIRPATH'}

    problems = list()
    for name in REQUIRED_PATHS[script_name]:
        value = globals().get(name, '')
        if not value:
            problems.append(f'  {name} — не задана')
            continue
        if check_exists and (name not in created_by_scripts) and (not os.path.exists(value)):
            problems.append(f"  {name} — путь не существует: '{value}'")

    if problems:
        problems_str = '\n'.join(problems)
        env_hint = (
            f"прочитан файл {ENV_FILEPATH}" if ENV_FILEPATH
            else f"файл .env не найден (ожидался в {REPO_ROOT} или {PIPELINE_ROOT})")
        raise ValueError(
            f'Конфигурация для {script_name}.py неполна:\n{problems_str}\n\n'
            f'Задайте переменные окружения или заполните файл .env '
            f'в корне репозитория (образец — .env.example).\n'
            f'Сейчас: {env_hint}.')
