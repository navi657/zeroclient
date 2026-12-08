import json
import mimetypes
import os
import sys
import threading
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from zeroclient.core.accounts import load_account_list, save_account_list
from zeroclient.core.config import (
    DEFAULT_JVM_ARGS,
    load_saved_data,
    normalize_secondary_color,
    save_data,
)
from zeroclient.core.content import (
    get_installed_mods,
    get_installed_resource_packs,
    get_installed_shader_packs,
    invalidate_local_cache,
)
from zeroclient.core.instances import (
    SUPPORTED_LOADERS,
    activate_instance,
    create_instance,
    get_instance_state,
    update_active_instance,
)
from zeroclient.core.modrinth import (
    fetch_versions_for_hits,
    get_modrinth_version,
    pick_best_version,
    search_modrinth_projects,
)
from zeroclient.core.paths import get_project_target_dir
from zeroclient.core.versions import get_clean_version_list
from zeroclient.p2p.bridge import P2PManager
from zeroclient.p2p.errors import P2PException
from zeroclient.services.content_installer import install_modrinth_mod
from zeroclient.services.game import cancel_launch, launch_game_process

def _web_root():
    """Фронтенд рядом с server.py; в сборке PyInstaller он в _MEIPASS/app/web."""
    if getattr(sys, "frozen", False):
        return os.path.join(sys._MEIPASS, "app", "web")
    return os.path.dirname(os.path.abspath(__file__))


WEB_ROOT = _web_root()


class WebLauncher:
    def __init__(self):
        self.status = "Можно играть"
        self.launching = False
        self.game_running = False
        self.jvm_args = None
        self.fullscreen_mode = False
        self.auto_copy_local_mods = True
        self.keep_launcher_open = False
        self.game_directory = None
        self.java_path = ""
        self._lock = threading.Lock()
        self._install_lock = threading.Lock()
        self.installing = False
        self.install_status = ""
        self.install_error = None

    def update_status(self, text):
        with self._lock:
            self.status = str(text)

    def mark_game_started(self):
        with self._lock:
            self.launching = False
            self.game_running = True
            self.status = "Готово"

    def withdraw(self):
        pass

    def deiconify(self):
        pass

    def restore_launcher(self):
        pass

    def request_quit(self):
        pass

    def quit(self):
        pass


launcher_app = WebLauncher()
p2p_manager = P2PManager()


def _json_response(handler, payload, status=200):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store")
    handler.end_headers()
    handler.wfile.write(data)


def _read_json(handler):
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(handler.rfile.read(length).decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        raise ValueError("Некорректный JSON")


class ZeroClientHTTPRequestHandler(BaseHTTPRequestHandler):
    server_version = "ZeroClient/1.0"

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path.startswith("/api/"):
            self.handle_api(path, urllib.parse.parse_qs(parsed.query))
            return

        if path == "/":
            path = "/index.html"
        relative = path.lstrip("/").replace("/", os.sep)
        file_path = os.path.abspath(os.path.join(WEB_ROOT, relative))
        if os.path.commonpath([file_path, os.path.abspath(WEB_ROOT)]) != os.path.abspath(WEB_ROOT):
            self.send_error(403)
            return
        if not os.path.isfile(file_path):
            self.send_error(404)
            return

        mime_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
        with open(file_path, "rb") as handle:
            data = handle.read()
        self.send_response(200)
        self.send_header("Content-Type", mime_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            body = _read_json(self)
        except ValueError as exc:
            _json_response(self, {"error": str(exc)}, 400)
            return

        if parsed.path == "/api/settings":
            self.save_settings(body)
        elif parsed.path == "/api/launch":
            self.launch(body)
        elif parsed.path == "/api/cancel":
            cancel_launch()
            launcher_app.status = "Отмена запуска..."
            _json_response(self, {"ok": True})
        elif parsed.path == "/api/install":
            self.install(body)
        elif parsed.path == "/api/delete":
            self.delete(body)
        elif parsed.path == "/api/account":
            self.save_account(body)
        elif parsed.path == "/api/instances":
            self.manage_instances(body)
        elif parsed.path == "/api/p2p/host":
            self.p2p_host(body)
        elif parsed.path == "/api/p2p/accept":
            self.p2p_accept(body)
        elif parsed.path == "/api/p2p/answer":
            _json_response(
                self,
                {"error": "Ответ передаётся автоматически через MQTT-сигнализацию"},
                410,
            )
        elif parsed.path == "/api/p2p/disconnect":
            p2p_manager.disconnect()
            _json_response(self, {"ok": True})
        else:
            _json_response(self, {"error": "Endpoint not found"}, 404)

    def handle_api(self, path, query):
        if path == "/api/p2p/status":
            _json_response(self, p2p_manager.snapshot())
            return
        if path == "/api/state":
            saved = load_saved_data()
            instance_state = get_instance_state()
            active_instance = instance_state["active_instance"]
            saved.update(
                {
                    "version": active_instance["version"],
                    "loader": active_instance["loader"],
                    "game_directory": active_instance["game_directory"],
                }
            )
            accounts = load_account_list()
            if saved["username"] and saved["username"] not in accounts:
                accounts.insert(0, saved["username"])
            if not accounts:
                accounts = [saved["username"] or "Player"]
            _json_response(
                self,
                {
                    "saved": saved,
                    "accounts": accounts,
                    **instance_state,
                    "versions": get_clean_version_list(
                        cached_only=True,
                        show_snapshots=saved["show_snapshots"],
                        show_beta=saved["show_beta"],
                        show_alpha=saved["show_alpha"],
                    ),
                    "status": launcher_app.status,
                    "launching": launcher_app.launching,
                    "game_running": launcher_app.game_running,
                    "installing": launcher_app.installing,
                },
            )
            return

        if path == "/api/versions":
            saved = load_saved_data()
            _json_response(
                self,
                {
                    "versions": get_clean_version_list(
                        show_snapshots=saved["show_snapshots"],
                        show_beta=saved["show_beta"],
                        show_alpha=saved["show_alpha"],
                    )
                },
            )
            return

        if path == "/api/search":
            query_text = (query.get("q", [""])[0]).strip()
            version = query.get("version", ["1.21.1"])[0]
            loader = query.get("loader", ["Vanilla"])[0]
            project_type = query.get("type", ["mod"])[0]
            search_id = uuid.uuid4().hex
            setattr(
                self.server,
                "search_result",
                {
                    "search_id": search_id,
                    "ready": False,
                },
            )
            threading.Thread(
                target=lambda: self._search_async(
                    search_id, query_text, version, loader, project_type
                ),
                daemon=True,
            ).start()
            _json_response(self, {"accepted": True, "search_id": search_id})
            return

        if path == "/api/search/status":
            result = getattr(self.server, "search_result", {"ready": False})
            if result.get("search_id") != query.get("search_id", [""])[0]:
                result = {"ready": False}
            _json_response(self, result)
            return

        if path == "/api/install/status":
            with launcher_app._install_lock:
                _json_response(
                    self,
                    {
                        "installing": launcher_app.installing,
                        "status": launcher_app.install_status,
                        "error": launcher_app.install_error,
                    },
                )
            return

        if path == "/api/installed":
            project_type = query.get("type", ["mod"])[0]
            if project_type == "resourcepack":
                items = get_installed_resource_packs()
            elif project_type == "shader":
                items = get_installed_shader_packs()
            else:
                items = get_installed_mods()
            _json_response(self, {"items": items})
            return

        _json_response(self, {"error": "Endpoint not found"}, 404)

    def _search_async(self, search_id, query_text, version, loader, project_type):
        try:
            hits = search_modrinth_projects(
                query=query_text,
                version=version,
                loader=loader,
                limit=20,
                project_type=project_type,
            )
            if hits:
                versions = fetch_versions_for_hits(hits, version, loader, project_type)
                for hit, known_versions in zip(hits, versions):
                    hit["project_type"] = project_type
                    hit["versions"] = [
                        {
                            "id": item.get("id"),
                            "name": item.get("name"),
                            "version_number": item.get("version_number"),
                        }
                        for item in known_versions
                        if item.get("id")
                    ]
                    hit["best_version"] = pick_best_version(
                        known_versions, version, loader, project_type
                    )
            result = {
                "search_id": search_id,
                "ready": True,
                "hits": hits,
                "error": None,
            }
        except Exception as exc:
            result = {
                "search_id": search_id,
                "ready": True,
                "hits": [],
                "error": str(exc),
            }
        if getattr(self.server, "search_result", {}).get("search_id") == search_id:
            setattr(self.server, "search_result", result)

    def p2p_host(self, body):
        try:
            lan_port = int(body.get("lan_port"))
            result = p2p_manager.start_host(lan_port)
            _json_response(self, result)
        except (TypeError, ValueError) as exc:
            p2p_manager.set_status("Ошибка", str(exc))
            _json_response(self, {"error": str(exc)}, 400)
        except (ConnectionError, OSError, TimeoutError, RuntimeError, P2PException) as exc:
            p2p_manager.set_status("Ошибка", str(exc))
            _json_response(self, {"error": str(exc)}, 503)

    def p2p_accept(self, body):
        try:
            code = str(body.get("code", "")).strip()
            result = p2p_manager.accept_invitation(code)
            _json_response(self, result)
        except (TypeError, ValueError) as exc:
            p2p_manager.set_status("Ошибка", str(exc))
            _json_response(self, {"error": str(exc)}, 400)
        except (ConnectionError, OSError, TimeoutError, RuntimeError, P2PException) as exc:
            p2p_manager.set_status("Ошибка", str(exc))
            _json_response(self, {"error": str(exc)}, 503)

    def save_settings(self, body):
        saved = load_saved_data()
        try:
            secondary_color = normalize_secondary_color(
                body.get("secondary_color", saved["secondary_color"])
            )
        except ValueError as exc:
            _json_response(self, {"error": str(exc)}, 400)
            return

        username = str(body.get("username", saved["username"])).strip()
        version = str(body.get("version", saved["version"])).strip()
        loader = str(body.get("loader", saved["loader"])).strip()
        if loader not in SUPPORTED_LOADERS:
            _json_response(self, {"error": "Неизвестный загрузчик"}, 400)
            return
        if not version:
            _json_response(self, {"error": "Выберите версию Minecraft"}, 400)
            return
        jvm_args = str(body.get("jvm_args", saved["jvm_args"] or DEFAULT_JVM_ARGS)).strip()
        game_directory = str(
            body.get("game_directory", saved["game_directory"]) or saved["game_directory"]
        )
        save_data(
            username,
            version,
            loader,
            jvm_args=jvm_args,
            fullscreen=bool(body.get("fullscreen", saved["fullscreen"])),
            auto_copy_local_mods=bool(
                body.get("auto_copy_local_mods", saved["auto_copy_local_mods"])
            ),
            keep_launcher_open=bool(body.get("keep_launcher_open", saved["keep_launcher_open"])),
            game_directory=game_directory,
            java_path=str(body.get("java_path", saved["java_path"]) or ""),
            secondary_color=secondary_color,
            show_snapshots=bool(body.get("show_snapshots", saved["show_snapshots"])),
            show_beta=bool(body.get("show_beta", saved["show_beta"])),
            show_alpha=bool(body.get("show_alpha", saved["show_alpha"])),
        )
        update_active_instance(version, loader, game_directory)
        launcher_app.jvm_args = jvm_args
        launcher_app.fullscreen_mode = bool(body.get("fullscreen", saved["fullscreen"]))
        launcher_app.auto_copy_local_mods = bool(
            body.get("auto_copy_local_mods", saved["auto_copy_local_mods"])
        )
        launcher_app.keep_launcher_open = bool(
            body.get("keep_launcher_open", saved["keep_launcher_open"])
        )
        launcher_app.game_directory = str(
            body.get("game_directory", saved["game_directory"]) or saved["game_directory"]
        )
        launcher_app.java_path = str(body.get("java_path", saved["java_path"]) or "")
        launcher_app.status = "Настройки сохранены"
        _json_response(self, {"ok": True})

    def save_account(self, body):
        username = str(body.get("username", "")).strip()
        if not username:
            _json_response(self, {"error": "Укажите никнейм"}, 400)
            return
        accounts = load_account_list()
        accounts = [username] + [item for item in accounts if item != username]
        save_account_list(accounts)
        saved = load_saved_data()
        save_data(
            username,
            str(body.get("version", saved["version"])),
            str(body.get("loader", saved["loader"])),
            jvm_args=saved["jvm_args"],
            fullscreen=saved["fullscreen"],
            auto_copy_local_mods=saved["auto_copy_local_mods"],
            keep_launcher_open=saved["keep_launcher_open"],
            game_directory=saved["game_directory"],
            java_path=saved["java_path"],
        )
        _json_response(self, {"ok": True, "accounts": accounts})

    def launch(self, body):
        username = str(body.get("username", "")).strip()
        version = str(body.get("version", "")).strip()
        loader = str(body.get("loader", "Vanilla")).strip()
        active_instance = get_instance_state()["active_instance"]
        game_directory = str(
            body.get("game_directory", active_instance["game_directory"])
            or active_instance["game_directory"]
        )
        username = "".join(char for char in username if char.isalnum() or char == "_")[:16]
        if len(username) < 3:
            _json_response(self, {"error": "Никнейм должен содержать минимум 3 символа"}, 400)
            return
        if not version:
            _json_response(self, {"error": "Выберите версию игры"}, 400)
            return
        if loader not in SUPPORTED_LOADERS:
            _json_response(self, {"error": "Неизвестный загрузчик"}, 400)
            return

        saved = load_saved_data()
        save_data(
            username,
            version,
            loader,
            jvm_args=saved["jvm_args"],
            fullscreen=saved["fullscreen"],
            auto_copy_local_mods=saved["auto_copy_local_mods"],
            keep_launcher_open=saved["keep_launcher_open"],
            game_directory=game_directory,
            java_path=saved["java_path"],
        )
        update_active_instance(version, loader, game_directory)
        accounts = load_account_list()
        accounts = [username] + [item for item in accounts if item != username]
        save_account_list(accounts)
        launcher_app.launching = True
        launcher_app.game_running = False
        launcher_app.status = "Инициализация запуска..."
        threading.Thread(
            target=self._launch_game,
            args=(username, version, loader),
            daemon=True,
        ).start()
        _json_response(self, {"ok": True})

    @staticmethod
    def _launch_game(username, version, loader):
        try:
            launch_game_process(username, version, launcher_app, loader)
        finally:
            launcher_app.launching = False
            launcher_app.game_running = False

    def install(self, body):
        slug = str(body.get("slug", "")).strip()
        if not slug:
            _json_response(self, {"error": "Не указан проект"}, 400)
            return
        project_type = str(body.get("type", "mod"))
        version = str(body.get("version", "1.21.1"))
        loader = str(body.get("loader", "Vanilla"))
        known_version = body.get("known_version")
        version_id = str(body.get("version_id", "")).strip()

        def status(text):
            with launcher_app._install_lock:
                launcher_app.install_status = text
            launcher_app.update_status(text)

        def job():
            try:
                install_modrinth_mod(
                    slug,
                    version,
                    loader,
                    status,
                    project_type,
                    get_modrinth_version(version_id) if version_id else known_version,
                )
                invalidate_local_cache()
                with launcher_app._install_lock:
                    launcher_app.install_status = "Установка завершена"
                    launcher_app.status = "Установка завершена"
            except Exception as exc:
                with launcher_app._install_lock:
                    launcher_app.install_error = str(exc)
                    launcher_app.install_status = f"Ошибка установки: {exc}"
                    launcher_app.status = launcher_app.install_status
            finally:
                with launcher_app._install_lock:
                    launcher_app.installing = False

        with launcher_app._install_lock:
            if launcher_app.installing:
                _json_response(self, {"error": "Дождитесь завершения текущей установки"}, 409)
                return
            launcher_app.installing = True
            launcher_app.install_status = "Начата установка..."
            launcher_app.install_error = None
            launcher_app.status = launcher_app.install_status
        threading.Thread(target=job, daemon=True).start()
        _json_response(self, {"ok": True})

    def manage_instances(self, body):
        action = str(body.get("action", ""))
        try:
            if "current_version" in body and "current_loader" in body:
                update_active_instance(
                    str(body["current_version"]).strip(),
                    str(body["current_loader"]).strip(),
                    str(body.get("current_game_directory", load_saved_data()["game_directory"])),
                )
            if action == "activate":
                result = activate_instance(str(body.get("id", "")))
            elif action == "create":
                result = create_instance(
                    body.get("name", ""),
                    str(body.get("version", "")).strip(),
                    str(body.get("loader", "Vanilla")).strip(),
                )
            else:
                _json_response(self, {"error": "Неизвестное действие"}, 400)
                return
        except (ValueError, RuntimeError) as exc:
            _json_response(self, {"error": str(exc)}, 400)
            return
        _json_response(self, {"ok": True, **result})

    def delete(self, body):
        name = str(body.get("name", "")).strip()
        project_type = str(body.get("type", "mod"))
        if not name:
            _json_response(self, {"error": "Не указано имя файла"}, 400)
            return
        target_dir = get_project_target_dir(project_type)
        path = os.path.abspath(os.path.join(target_dir, name))
        if os.path.commonpath([path, os.path.abspath(target_dir)]) != os.path.abspath(target_dir):
            _json_response(self, {"error": "Недопустимый путь"}, 400)
            return
        if not os.path.isfile(path):
            _json_response(self, {"error": "Файл не найден"}, 404)
            return
        os.remove(path)
        invalidate_local_cache()
        launcher_app.status = f"Удалено: {name}"
        _json_response(self, {"ok": True})

    def log_message(self, format, *args):
        return


def create_server(host="127.0.0.1", port=8765):
    return ThreadingHTTPServer((host, port), ZeroClientHTTPRequestHandler)
