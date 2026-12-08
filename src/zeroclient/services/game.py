"""Офлайн-UUID, копирование локальных модов и запуск игры.

`minecraft_launcher_lib` импортируется лениво — при старте GUI он не нужен.
Вся работа с диском/сетью идёт здесь, в фоновом потоке: GUI только получает
статусы через `update_status`.
"""

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import threading
import uuid

from ..core.config import DEFAULT_JVM_ARGS
from ..core.paths import (
    get_game_directory,
    get_mods_directory,
    list_archives,
)
from ..core.servers import DEFAULT_SERVERS, add_default_servers
from .content_installer import download_url

LAUNCHER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Запуск делается один раз: повторные клики по «ИГРАТЬ» игнорируются
_launch_lock = threading.Lock()
_process = None
_cancelled = threading.Event()


class LaunchCancelled(Exception):
    """Пользователь отменил запуск."""


def get_offline_uuid(name):
    """UUID офлайн-игрока (как в Minecraft: MD5 от 'OfflinePlayer:<ник>')."""
    hash_bytes = hashlib.md5(f"OfflinePlayer:{name}".encode("utf-8")).digest()
    return str(uuid.UUID(bytes=hash_bytes))


def copy_local_mods(source_dir, target_dir, ui_app=None):
    """Копирует .jar/.zip из source_dir в target_dir, пропуская существующие."""
    if not os.path.isdir(source_dir):
        return 0
    os.makedirs(target_dir, exist_ok=True)
    copied = 0
    try:
        for name, src, _size in list_archives(source_dir):
            dst = os.path.join(target_dir, name)
            if not os.path.exists(dst):
                shutil.copy2(src, dst)
                copied += 1
        if ui_app and copied:
            ui_app.update_status(f"Скопировано локальных модов: {copied}")
    except Exception:
        pass
    return copied


def copy_mods_to_instances(local_mods_folder, mods_dir, ui_app=None):
    """Копирует локальные моды в рабочую игру и во все соседние .minecraft* папки."""
    total = copy_local_mods(local_mods_folder, mods_dir, ui_app)
    try:
        for entry in os.listdir(LAUNCHER_ROOT):
            if not entry.startswith(".minecraft"):
                continue
            other_root = os.path.join(LAUNCHER_ROOT, entry)
            other_mods = os.path.join(other_root, "mods")
            if not os.path.isdir(other_root) or not os.path.isdir(other_mods):
                continue
            if os.path.abspath(other_mods) == os.path.abspath(mods_dir):
                continue
            copied = copy_local_mods(local_mods_folder, other_mods, ui_app)
            total += copied
            if copied and ui_app:
                ui_app.update_status(f"Скопировано {copied} в {entry}")
    except Exception:
        pass
    if total and ui_app:
        ui_app.update_status(f"Скопировано локальных модов: {total}")
    return total


# --- ВЕРСИИ / JAVA / ЗАГРУЗЧИКИ ---


def _fabric_version_id(minecraft_lib, minecraft_directory, target_version):
    """Уже установленный Fabric-профиль для нужной версии игры (или None)."""
    try:
        installed = minecraft_lib.utils.get_installed_versions(minecraft_directory)
    except Exception:
        return None
    suffix = f"-{target_version}"
    for item in installed:
        version_id = item["id"]
        if version_id.startswith("fabric-loader") and version_id.endswith(suffix):
            return version_id
    return None


def _forge_version_id(minecraft_lib, minecraft_directory, target_version):
    """Return an installed Forge profile for the requested Minecraft version."""
    try:
        installed = minecraft_lib.utils.get_installed_versions(minecraft_directory)
    except Exception:
        return None
    prefix = f"{target_version}-forge-"
    for item in installed:
        version_id = item["id"]
        if version_id.startswith(prefix):
            return version_id
    return None


def _resolve_java(minecraft_lib, version_id, minecraft_directory, ui_app, java_path=""):
    """Java: путь из настроек → рантайм Mojang для версии → любой установленный."""
    if java_path and os.path.isfile(java_path):
        return java_path

    java_name = None
    try:
        runtime_info = minecraft_lib.runtime.get_version_runtime_information(
            version_id, minecraft_directory
        )
        if isinstance(runtime_info, dict):
            java_name = runtime_info.get("name")
    except Exception:
        java_name = None

    candidates = [name for name in (java_name, "java-runtime-gamma") if name]
    try:
        installed_runtimes = (
            minecraft_lib.runtime.get_installed_jvm_runtimes(minecraft_directory) or []
        )
    except Exception:
        installed_runtimes = []
    candidates += [name for name in installed_runtimes if name not in candidates]

    for name in candidates:
        try:
            java_executable = minecraft_lib.runtime.get_executable_path(name, minecraft_directory)
        except Exception:
            java_executable = None
        if java_executable and os.path.isfile(java_executable):
            return java_executable

    # Ничего не нашли — ставим рантайм (долго, но без Java игра не стартует)
    java_name = java_name or "java-runtime-gamma"
    if ui_app:
        ui_app.update_status("Скачивание Java (это займёт время)...")
    try:
        minecraft_lib.runtime.install_jvm_runtime(java_name, minecraft_directory)
    except Exception:
        pass
    try:
        return minecraft_lib.runtime.get_executable_path(java_name, minecraft_directory)
    except Exception:
        return None


def _ensure_version(minecraft_lib, version_id, minecraft_directory, ui_app):
    if ui_app:
        ui_app.update_status("Проверка и загрузка Minecraft...")
    minecraft_lib.install.install_minecraft_version(
        version_id,
        minecraft_directory,
        callback=_install_callbacks(ui_app),
    )
    _ensure_minecraft_client_jar(version_id, minecraft_directory, ui_app)


def _ensure_minecraft_client_jar(version_id, minecraft_directory, ui_app):
    metadata_path = os.path.join(
        minecraft_directory,
        "versions",
        version_id,
        f"{version_id}.json",
    )
    try:
        with open(metadata_path, "r", encoding="utf-8") as handle:
            version_data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Не удалось прочитать метаданные Minecraft {version_id}: {exc}"
        ) from exc

    client = (version_data.get("downloads") or {}).get("client") or {}
    download_url_value = client.get("url")
    expected_sha1 = client.get("sha1")
    if not download_url_value:
        raise RuntimeError(f"В метаданных Minecraft {version_id} нет ссылки на client.jar")

    client_jar_path = os.path.join(
        minecraft_directory,
        "versions",
        version_id,
        f"{version_id}.jar",
    )
    if _sha1_matches(client_jar_path, expected_sha1):
        return
    if (
        not expected_sha1
        and os.path.isfile(client_jar_path)
        and os.path.getsize(client_jar_path) > 0
    ):
        return

    if ui_app:
        ui_app.update_status("Повторная загрузка client.jar...")
    download_url(download_url_value, client_jar_path, expected_sha1)

    if expected_sha1 and not _sha1_matches(client_jar_path, expected_sha1):
        raise RuntimeError(f"Контрольная сумма client.jar для Minecraft {version_id} не совпала")
    if not expected_sha1 and (
        not os.path.isfile(client_jar_path) or os.path.getsize(client_jar_path) == 0
    ):
        raise RuntimeError(f"Не удалось скачать client.jar для Minecraft {version_id}")


def _sha1_matches(path, expected_sha1):
    if not expected_sha1 or not os.path.isfile(path):
        return False
    digest = hashlib.sha1(usedforsecurity=False)
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower() == expected_sha1.lower()


def _install_callbacks(ui_app):
    if not ui_app:
        return {}

    def set_status(text):
        label = str(text)
        if label.startswith("Download "):
            label = f"Скачивание {label.removeprefix('Download ')}"
        ui_app.update_status(label)

    return {"setStatus": set_status}


def _ensure_fabric_version(minecraft_lib, version, minecraft_directory, java, ui_app):
    callback = _install_callbacks(ui_app)
    fabric_id = _fabric_version_id(minecraft_lib, minecraft_directory, version)
    if fabric_id:
        if ui_app:
            ui_app.update_status("Проверка и загрузка Fabric...")
        minecraft_lib.install.install_minecraft_version(
            fabric_id,
            minecraft_directory,
            callback=callback,
        )
        return fabric_id

    if ui_app:
        ui_app.update_status("Установка Fabric...")
    minecraft_lib.fabric.install_fabric(
        version,
        minecraft_directory,
        java=java,
        callback=callback,
    )
    fabric_id = _fabric_version_id(minecraft_lib, minecraft_directory, version)
    if not fabric_id:
        raise RuntimeError("Fabric-профиль не появился после установки")
    return fabric_id


def _jvm_arguments(raw):
    raw = (raw or "").strip() or DEFAULT_JVM_ARGS
    try:
        arguments = shlex.split(raw)
    except ValueError:
        arguments = raw.split()
    return arguments or DEFAULT_JVM_ARGS.split()


# --- ОТМЕНА И ОСТАНОВКА ---


def cancel_launch():
    """Отменить запуск до старта процесса игры."""
    _cancelled.set()


def is_launching():
    return _launch_lock.locked()


def stop_game():
    """Прервать запущенную игру (закрытие лаунчера)."""
    cancel_launch()
    process = _process
    if process is not None and process.poll() is None:
        try:
            process.terminate()
        except Exception:
            pass


# --- ЗАПУСК ---


def launch_game_process(username, version, ui_app, loader):
    """Запуск Minecraft с модами; блокирующий вызов — вызывайте из потока."""
    global _process
    if not _launch_lock.acquire(blocking=False):
        if ui_app:
            ui_app.update_status("Игра уже запускается...")
        return False
    try:
        _cancelled.clear()
        _launch(username, version, ui_app, loader)
        return True
    except LaunchCancelled:
        if ui_app:
            ui_app.update_status("Запуск отменён")
        return False
    except Exception as exc:  # noqa: BLE001 — ошибка должна попасть в UI, а не в консоль
        if ui_app:
            ui_app.update_status(f"Ошибка запуска: {exc}")
        return False
    finally:
        _launch_lock.release()


def _launch(username, version, ui_app, loader):
    global _process
    import minecraft_launcher_lib as minecraft_lib

    def status(text):
        if ui_app:
            ui_app.update_status(text)

    status("Подготовка...")
    minecraft_directory = get_game_directory()
    mods_dir = get_mods_directory()
    os.makedirs(minecraft_directory, exist_ok=True)

    raw_jvm = None
    jvm_args_var = getattr(ui_app, "jvm_args_var", None)
    if jvm_args_var is not None:
        try:
            raw_jvm = jvm_args_var.get()
        except Exception:
            raw_jvm = None
    jvm_arguments = _jvm_arguments(raw_jvm or getattr(ui_app, "jvm_args", None))

    try:
        add_default_servers(minecraft_directory, DEFAULT_SERVERS)
    except Exception:
        pass

    local_mods_folder = os.path.join(LAUNCHER_ROOT, "mods")
    if os.path.isdir(local_mods_folder) and getattr(ui_app, "auto_copy_local_mods", True):
        status("Копирование локальных модов...")
        copy_mods_to_instances(local_mods_folder, mods_dir, ui_app)

    # 1. Ванильная версия
    _ensure_version(minecraft_lib, version, minecraft_directory, ui_app)

    # 2. Java for the requested Minecraft profile.
    status("Проверка Java...")
    java_executable = _resolve_java(
        minecraft_lib,
        version,
        minecraft_directory,
        ui_app,
        java_path=getattr(ui_app, "java_path", "") or "",
    )

    # 3. Install and launch the selected loader profile, not the vanilla profile.
    active_version_id = version
    if (loader or "").lower() == "fabric":
        active_version_id = _ensure_fabric_version(
            minecraft_lib,
            version,
            minecraft_directory,
            java_executable,
            ui_app,
        )
    elif (loader or "").lower() == "forge":
        forge_id = _forge_version_id(minecraft_lib, minecraft_directory, version)
        if not forge_id:
            status("Установка Forge...")
            forge_version = minecraft_lib.forge.find_forge_version(version)
            if not forge_version:
                raise RuntimeError(f"Forge не поддерживает Minecraft {version}")
            minecraft_lib.forge.install_forge_version(
                forge_version, minecraft_directory, java=java_executable
            )
            forge_id = minecraft_lib.forge.forge_to_installed_version(forge_version)
        if not forge_id:
            raise RuntimeError("Forge-профиль не появился после установки")
        active_version_id = forge_id

    options = {
        "username": username,
        "uuid": get_offline_uuid(username),
        "token": "00000000000000000000000000000000",
        "jvmArguments": jvm_arguments,
        "launcherName": "ZeroClient",
        "launcherVersion": "1.1.0",
    }

    status("Сборка параметров...")
    launch_command = minecraft_lib.command.get_minecraft_command(
        active_version_id, minecraft_directory, options
    )
    if java_executable and launch_command:
        launch_command[0] = java_executable

    if _cancelled.is_set():
        raise LaunchCancelled()

    mods_count = len(list_archives(mods_dir)) if os.path.isdir(mods_dir) else 0
    status(f"Запуск {active_version_id} — {mods_count} mods")

    hide = getattr(ui_app, "withdraw_launcher", None)
    if callable(hide):
        hide()
    elif hasattr(ui_app, "withdraw"):
        ui_app.withdraw()

    _process = subprocess.Popen(launch_command, cwd=minecraft_directory)
    mark_started = getattr(ui_app, "mark_game_started", None)
    if callable(mark_started):
        mark_started()
    _process.wait()
    _process = None

    if getattr(ui_app, "keep_launcher_open", False):
        restore = getattr(ui_app, "restore_launcher", None)
        if callable(restore):
            restore()
        elif hasattr(ui_app, "deiconify"):
            ui_app.deiconify()
    else:
        quit_app = getattr(ui_app, "request_quit", None) or getattr(ui_app, "quit", None)
        if callable(quit_app):
            quit_app()
