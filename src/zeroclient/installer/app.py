import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import zipfile
from ctypes import create_unicode_buffer, windll
from pathlib import Path, PurePosixPath, PureWindowsPath

import webview

APP_NAME = "ZeroClient"
APP_VERSION = "1.1.0"
BACKGROUND_COLOR = "#090b10"


def resource_path(relative_path):
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return root / relative_path


def default_install_directory():
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        local_app_data = str(Path.home() / "AppData" / "Local")
    return str(Path(local_app_data) / "Programs" / APP_NAME)


def _safe_extract_payload(archive_path, destination, progress=None):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        total_size = sum(entry.file_size for entry in entries) or 1
        extracted_size = 0

        for entry in entries:
            posix_path = PurePosixPath(entry.filename.replace("\\", "/"))
            windows_path = PureWindowsPath(entry.filename)
            mode = entry.external_attr >> 16
            if (
                posix_path.is_absolute()
                or windows_path.is_absolute()
                or windows_path.drive
                or ".." in posix_path.parts
                or stat.S_ISLNK(mode)
                or (stat.S_IFMT(mode) and stat.S_IFMT(mode) not in (stat.S_IFREG, stat.S_IFDIR))
            ):
                raise ValueError(f"Недопустимый путь в архиве: {entry.filename}")

            target = destination.joinpath(*posix_path.parts)
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue

            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
            extracted_size += entry.file_size
            if progress:
                progress(10 + int(55 * extracted_size / total_size), "Распаковка ZeroClient")


def install_payload(archive_path, destination, progress=None):
    destination = Path(os.path.expandvars(os.path.expanduser(destination))).resolve()
    if destination == Path(destination.anchor):
        raise ValueError("Выберите папку для установки, а не корень диска")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".zeroclient-install-",
        dir=destination.parent,
    ) as temporary_directory:
        staged_app = Path(temporary_directory) / "app"
        _safe_extract_payload(archive_path, staged_app, progress)

        files = [path for path in staged_app.rglob("*") if path.is_file()]
        for index, source in enumerate(files, start=1):
            target = destination / source.relative_to(staged_app)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            if progress:
                progress(
                    65 + int(25 * index / max(len(files), 1)),
                    "Копирование файлов лаунчера",
                )

    marker = destination / ".zeroclient-install.json"
    marker.write_text(
        json.dumps({"name": APP_NAME, "version": APP_VERSION}, ensure_ascii=False),
        encoding="utf-8",
    )
    if progress:
        progress(95, "Создание ярлыков")
    return destination


def _powershell_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def _desktop_directory():
    """Рабочий стол пользователя (учитывает OneDrive/русскую локализацию)."""
    try:
        buffer = create_unicode_buffer(1024)
        if windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buffer) == 0 and buffer.value:
            return Path(buffer.value)
    except OSError:
        pass
    return Path(os.environ["USERPROFILE"]) / "Desktop"


def create_shortcuts(install_directory, desktop_shortcut):
    install_directory = Path(install_directory)
    executable = install_directory / f"{APP_NAME}.exe"
    start_menu = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    desktop = _desktop_directory()

    shortcut_specs = [(start_menu / f"{APP_NAME}.lnk", executable)]
    if desktop_shortcut:
        shortcut_specs.append((desktop / f"{APP_NAME}.lnk", executable))

    commands = []
    for shortcut_path, target_path in shortcut_specs:
        commands.extend(
            [
                f"[IO.Directory]::CreateDirectory({_powershell_literal(shortcut_path.parent)}) | Out-Null",
                "$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut("
                f"{_powershell_literal(shortcut_path)})",
                f"$shortcut.TargetPath = {_powershell_literal(target_path)}",
                f"$shortcut.WorkingDirectory = {_powershell_literal(install_directory)}",
                "$shortcut.Save()",
            ]
        )

    subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "; ".join(commands),
        ],
        check=True,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


class InstallerApi:
    def __init__(self, payload_path):
        self.payload_path = Path(payload_path)
        self.window = None
        self._install_lock = threading.Lock()
        self._install_directory = None
        self._browse_lock = threading.Lock()

    def get_default_install_directory(self):
        return default_install_directory()

    def browse_for_folder(self, current_directory):
        # Диалог выбора папки — отдельный GUI-процесс. Без своего видимого окна
        # Windows завершает его сразу после старта, поэтому диалог «не открывался».
        if not self._browse_lock.acquire(blocking=False):
            return ""
        try:
            initial_directory = str(
                Path(
                    os.path.expandvars(
                        os.path.expanduser(current_directory or default_install_directory())
                    )
                )
            )
            script = "\n".join(
                [
                    "Add-Type -AssemblyName System.Windows.Forms",
                    "$dialog = New-Object System.Windows.Forms.FolderBrowserDialog",
                    "$dialog.Description = 'Выберите папку установки'",
                    "$dialog.ShowNewFolderButton = $true",
                    f"$dialog.SelectedPath = {_powershell_literal(initial_directory)}",
                    "Add-Type -AssemblyName System.Drawing",
                    "$owner = New-Object System.Windows.Forms.Form",
                    "$owner.Text = 'ZeroClient Setup'",
                    "$owner.StartPosition = 'CenterScreen'",
                    "$owner.Size = New-Object System.Drawing.Size(1, 1)",
                    "$owner.ShowInTaskbar = $false",
                    "$owner.Opacity = 0",
                    "$owner.TopMost = $true",
                    "$owner.Show()",
                    "$owner.Activate()",
                    "$result = $dialog.ShowDialog($owner)",
                    "$owner.Close()",
                    "if ($result -eq [System.Windows.Forms.DialogResult]::OK) "
                    "{ [Console]::Out.Write($dialog.SelectedPath) }",
                ]
            )
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-STA",
                    "-NonInteractive",
                    "-Command",
                    script,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=600,
            )
            return result.stdout.strip() if result.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""
        finally:
            self._browse_lock.release()

    def browse_for_folders(self, current_directory):
        return self.browse_for_folder(current_directory)

    def _publish_progress(self, percent, message):
        self.window.evaluate_js(
            "window.setInstallProgress("
            f"{int(percent)}, {json.dumps(message, ensure_ascii=False)}"
            ")"
        )

    def install(self, destination, desktop_shortcut):
        if not self._install_lock.acquire(blocking=False):
            return {"ok": False, "error": "Установка уже выполняется"}

        try:
            if not self.payload_path.is_file():
                raise FileNotFoundError("Не найден пакет ZeroClient внутри установщика")
            self._publish_progress(5, "Подготовка установки")
            self._install_directory = install_payload(
                self.payload_path,
                destination,
                progress=self._publish_progress,
            )
            create_shortcuts(self._install_directory, bool(desktop_shortcut))
            self._publish_progress(100, "Установка завершена")
            return {"ok": True, "install_directory": str(self._install_directory)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            self._install_lock.release()

    def launch(self):
        if not self._install_directory:
            return {"ok": False, "error": "Сначала установите ZeroClient"}

        executable = self._install_directory / f"{APP_NAME}.exe"
        if not executable.is_file():
            return {"ok": False, "error": f"Файл лаунчера не найден: {executable}"}

        subprocess.Popen(
            [str(executable)],
            cwd=str(self._install_directory),
            close_fds=True,
            creationflags=(
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            ),
        )
        return {"ok": True}

    def close_window(self):
        if self.window:
            self.window.destroy()
        return {"ok": True}


def main():
    if sys.platform != "win32":
        raise RuntimeError("Установщик ZeroClient предназначен для Windows")

    ui_path = resource_path(Path("installer") / "web" / "index.html")
    payload_path = resource_path(Path("payload") / "launcher_payload.zip")
    api = InstallerApi(payload_path)
    window = webview.create_window(
        "ZeroClient Setup",
        str(ui_path),
        js_api=api,
        width=1060,
        height=720,
        min_size=(900, 640),
        resizable=False,
        confirm_close=False,
        background_color=BACKGROUND_COLOR,
    )
    api.window = window
    if sys.platform == "win32":
        webview.start(debug=False, gui="edgechromium")
    else:
        webview.start(debug=False)


if __name__ == "__main__":
    main()
