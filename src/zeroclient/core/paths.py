"""Директории игры и установленного контента."""

import os

from .config import DEFAULT_GAME_DIR, load_saved_data

_ARCHIVE_EXTENSIONS = (".jar", ".zip")


def get_game_directory():
    """Рабочая директория game, выбранная в настройках."""
    try:
        return os.path.abspath(load_saved_data()["game_directory"])
    except Exception:
        return DEFAULT_GAME_DIR


def get_minecraft_directory():
    """Рабочая директория игры для этого лаунчера."""
    return get_game_directory()


def _ensure(path):
    os.makedirs(path, exist_ok=True)
    return path


def get_mods_directory():
    return _ensure(os.path.join(get_game_directory(), "mods"))


def get_resource_packs_directory():
    return _ensure(os.path.join(get_game_directory(), "resourcepacks"))


def get_shader_packs_directory():
    return _ensure(os.path.join(get_game_directory(), "shaderpacks"))


def get_project_target_dir(project_type):
    """Директория для установки контента нужного типа."""
    if project_type == "mod":
        return get_mods_directory()
    if project_type == "resourcepack":
        return get_resource_packs_directory()
    if project_type in {"shader", "shaderpack"}:
        return get_shader_packs_directory()
    return get_game_directory()


def is_archive(name):
    return name.lower().endswith(_ARCHIVE_EXTENSIONS)


def list_archives(directory):
    """Список (имя, путь, размер) для .jar/.zip в директории."""
    result = []
    try:
        for name in sorted(os.listdir(directory)):
            if not is_archive(name):
                continue
            path = os.path.join(directory, name)
            if not os.path.isfile(path):
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            result.append((name, path, size))
    except OSError:
        return []
    return result


def read_local_signatures(directory):
    """Быстрый локальный индекс файлов для определения «уже установлено».

    Для каждого файла читаем только начало jar-архива (заголовки + маленькие
    метаданные), сами классы не распаковываются — десятки файлов обрабатываются
    за считанные миллисекунды.
    """
    from .content import analyze_mod

    signatures = {}
    for name, path, size in list_archives(directory):
        info = analyze_mod(path, name)
        signatures[name.lower()] = info
    return signatures
