"""Скачивание файлов Modrinth и установка контента (с зависимостями)."""

import hashlib
import os
import shutil
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

from ..core.config import USER_AGENT
from ..core.content import pick_file_for_loader, remember_installed
from ..core.modrinth import get_best_modrinth_version, modrinth_api_request
from ..core.paths import get_project_target_dir

_RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}
_DOWNLOAD_RETRIES = 2


def _open_url(request, timeout):
    return urllib.request.build_opener().open(request, timeout=timeout)


def download_url(url, destination, expected_sha1=None):
    directory = os.path.dirname(destination)
    last_error = None
    for attempt in range(_DOWNLOAD_RETRIES + 1):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        descriptor, temporary_path = tempfile.mkstemp(dir=directory, suffix=".part")
        os.close(descriptor)
        try:
            with _open_url(request, timeout=60) as response, open(temporary_path, "wb") as output:
                shutil.copyfileobj(response, output, length=1024 * 1024)

            if expected_sha1:
                digest = hashlib.sha1(usedforsecurity=False)
                with open(temporary_path, "rb") as downloaded:
                    for chunk in iter(lambda: downloaded.read(1024 * 1024), b""):
                        digest.update(chunk)
                if digest.hexdigest().lower() != expected_sha1.lower():
                    raise ValueError(f"Контрольная сумма файла не совпала: {url}")

            os.replace(temporary_path, destination)
            return destination
        except urllib.error.HTTPError as exc:
            if exc.code not in _RETRYABLE_HTTP_CODES:
                raise
            last_error = exc
            exc.close()
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last_error = exc
        finally:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)

        if attempt < _DOWNLOAD_RETRIES:
            time.sleep(0.25 * (attempt + 1))

    raise last_error


_download = download_url


def install_modrinth_mod(
    project_slug,
    version="1.21.1",
    loader="Vanilla",
    status_callback=None,
    project_type="mod",
    known_version=None,
):
    """Скачивает и устанавливает выбранный объект из Modrinth.

    `known_version` — версия из результата поиска (если GUI её уже получил),
    это экономит один запрос к API.
    """
    target_dir = get_project_target_dir(project_type)

    try:
        mod_version = known_version or get_best_modrinth_version(
            project_slug, version, loader, project_type
        )
        if not mod_version:
            raise ValueError(f"Не удалось найти подходящую версию для {project_slug}")

        files = mod_version.get("files") or []
        if not files:
            raise ValueError(f"У проекта {project_slug} нет файлов для скачивания")

        file_info = pick_file_for_loader(files, loader)
        file_url = file_info.get("url")
        if not file_url:
            raise ValueError(f"У версии {project_slug} нет прямой ссылки на файл")

        filename = file_info.get("filename") or f"{project_slug}.jar"
        destination = os.path.join(target_dir, filename)
        title = mod_version.get("name") or project_slug

        if os.path.isfile(destination) and zipfile.is_zipfile(destination):
            if status_callback:
                status_callback(f"Уже установлено: {title}")
            return destination

        if status_callback:
            status_callback(f"Скачивание {title}...")

        _download(file_url, destination, (file_info.get("hashes") or {}).get("sha1"))
        remember_installed(mod_version)

        dependencies = mod_version.get("dependencies") or []
        required = [dep for dep in dependencies if dep.get("dependency_type") in ("required",)]
        if required:
            if status_callback:
                status_callback(f"Зависимости: {title} ({len(required)})")
            install_dependencies(required, version, loader, status_callback, project_type)

        if status_callback:
            status_callback(f"Установлено: {title}")
        return destination

    except Exception as exc:
        if status_callback:
            status_callback(f"Ошибка: {exc}")
        raise


def _version_for_dependency(dep, version, loader, project_type):
    """Подбирает версию зависимости: по version_id из манифеста или по проекту."""
    version_id = dep.get("version_id")
    if version_id:
        try:
            return modrinth_api_request(f"version/{version_id}")
        except Exception:
            pass

    project_id = dep.get("project_id")
    if not project_id:
        return None
    try:
        return get_best_modrinth_version(project_id, version, loader, project_type)
    except Exception:
        return None


def install_dependencies(dependencies, version, loader, status_callback=None, project_type="mod"):
    """Устанавливает обязательные зависимости (параллельно, каждый — в своём потоке)."""

    def handle(dep):
        try:
            dep_version = _version_for_dependency(dep, version, loader, project_type)
            if not dep_version:
                return
            files = dep_version.get("files") or []
            if not files:
                return
            file_info = pick_file_for_loader(files, loader)
            filename = file_info.get("filename")
            file_url = file_info.get("url")
            if not filename or not file_url:
                raise ValueError("У файла зависимости нет имени или прямой ссылки")
            target_dir = get_project_target_dir(project_type)
            destination = os.path.join(target_dir, filename)
            if os.path.isfile(destination) and zipfile.is_zipfile(destination):
                return
            if status_callback:
                status_callback(f"Установка зависимости: {dep_version.get('name') or filename}...")
            _download(file_url, destination, (file_info.get("hashes") or {}).get("sha1"))
            remember_installed(dep_version)
        except Exception as exc:
            if status_callback:
                status_callback(f"Не удалось установить зависимость: {exc}")

    if dependencies:
        with ThreadPoolExecutor(max_workers=min(4, len(dependencies))) as pool:
            list(pool.map(handle, dependencies))


def download_many(items, workers=4):
    """Скачивание нескольких файлов параллельно (пригодится для обновлений)."""

    def job(item):
        url, destination = item
        return _download(url, destination)

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items) or 1))) as pool:
        return list(pool.map(job, items))


__all__ = [
    "download_url",
    "install_modrinth_mod",
    "install_dependencies",
    "download_many",
    "get_best_modrinth_version",
]
