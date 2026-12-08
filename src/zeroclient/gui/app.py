import os
import sys
import threading

# Запуск из любой папки: корень src нужен, чтобы пакет zeroclient импортировался без установки
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import customtkinter as ctk

from zeroclient.core.accounts import load_account_list, save_account_list

# Только лёгкие модули: customtkinter и minecraft_launcher_lib при старте не нужны.
# minecraft_launcher_lib (≈150 мс + сетевые манифесты) импортируется лениво —
# в фоновом потоке при старте игры (services.game) и при обновлении версий.
from zeroclient.core.config import load_saved_data, save_data
from zeroclient.core.content import (
    get_installed_mods,
    get_installed_resource_packs,
    get_installed_shader_packs,
    installed_keys,
    invalidate_local_cache,
    is_installed,
    pick_file_for_loader,
    scan_local_content,
)
from zeroclient.core.modrinth import (
    TYPE_ALIASES,
    fetch_versions_for_hits,
    get_project,
    pick_best_version,
    search_modrinth_projects,
)
from zeroclient.core.paths import (
    get_mods_directory,
    get_project_target_dir,
    get_resource_packs_directory,
    get_shader_packs_directory,
    is_archive,
)
from zeroclient.core.versions import get_clean_version_list
from zeroclient.gui.workers import BackgroundTasks
from zeroclient.services.content_installer import install_modrinth_mod
from zeroclient.services.game import launch_game_process, stop_game
from zeroclient.ui import (
    COLOR_ACCENT_MUTED,
    COLOR_BG_MAIN,
    COLOR_BG_SECONDARY,
    COLOR_BG_TERTIARY,
    COLOR_BORDER,
    COLOR_BUTTON,
    COLOR_BUTTON_HOVER,
    COLOR_DANGER,
    COLOR_SUCCESS,
    COLOR_TEXT_ACCENT,
    COLOR_TEXT_PRIMARY,
    COLOR_TEXT_SECONDARY,
    accent_button,
    card_frame,
    font,
)
from zeroclient.ui.animations import animate_color_transition, animate_position_transition
from zeroclient.ui.thumbnails import ThumbnailLoader


def get_thumbnail_image(url, size=(64, 64)):
    """Запасной путь (синхронный): используется, только если ThumbnailLoader недоступен."""
    if not url:
        return None
    try:
        import io
        import urllib.request

        from PIL import Image, ImageOps

        request = urllib.request.Request(url, headers={"User-Agent": "ZeroClient/1.1"})
        with urllib.request.urlopen(request, timeout=10) as response:
            image = Image.open(io.BytesIO(response.read())).convert("RGBA")
        image = ImageOps.fit(image, size, method=Image.Resampling.BILINEAR)
        return ctk.CTkImage(dark_image=image, light_image=image, size=size)
    except Exception:
        return None


class InstalledModCard(ctk.CTkFrame):
    def __init__(self, parent, mod_info, on_delete=None, **kwargs):
        super().__init__(parent, **kwargs)
        self.configure(
            fg_color=COLOR_BG_SECONDARY, corner_radius=10, border_width=1, border_color=COLOR_BORDER
        )
        self.grid_columnconfigure(1, weight=1)
        self.mod_info = mod_info
        self.on_delete = on_delete

        loader_type = mod_info.get("mod_info", {}).get("mod_loader", "JAR")
        if loader_type == "Fabric":
            icon_emoji = "🧩"
        elif loader_type == "Forge":
            icon_emoji = "⚙️"
        else:
            icon_emoji = "📦"

        icon_label = ctk.CTkLabel(
            self,
            text=icon_emoji,
            font=ctk.CTkFont(family="Segoe UI", size=20),
            text_color=COLOR_TEXT_ACCENT,
        )
        icon_label.grid(row=0, column=0, padx=12, pady=12)

        info_frame = ctk.CTkFrame(self, fg_color="transparent")
        info_frame.grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=12)
        info_frame.grid_columnconfigure(0, weight=1)

        name = os.path.basename(mod_info["name"])
        name_label = ctk.CTkLabel(
            info_frame,
            text=name,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
            anchor="w",
        )
        name_label.grid(row=0, column=0, sticky="ew")

        size_mb = mod_info["size"] / (1024 * 1024)
        meta_text = f"💾 {size_mb:.1f}MB  •  {loader_type}"
        meta_label = ctk.CTkLabel(
            info_frame,
            text=meta_text,
            font=ctk.CTkFont(family="Segoe UI", size=8),
            text_color=COLOR_TEXT_SECONDARY,
            anchor="w",
        )
        meta_label.grid(row=1, column=0, sticky="ew", pady=(3, 0))

        if self.on_delete:
            delete_btn = ctk.CTkButton(
                self,
                text="✕",
                width=32,
                height=32,
                font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
                fg_color=COLOR_DANGER,
                hover_color="#da3633",
                text_color=COLOR_TEXT_PRIMARY,
                corner_radius=8,
                command=lambda: self.on_delete(mod_info["name"]),
            )
            delete_btn.grid(row=0, column=2, padx=(0, 10), pady=12)


class ModBrowserPanel(ctk.CTkFrame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.project_type = "mod"
        # Иконки качает общий пул (4 потока), а не поток на каждую карточку
        self._thumbnail_cache = {}
        self._thumbs = ThumbnailLoader(self.app) if ThumbnailLoader else None
        self._search_token = 0
        self._loaded = False
        self.configure(fg_color=COLOR_BG_MAIN)
        self.grid_columnconfigure(0, minsize=260, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self.installed_panel = ctk.CTkFrame(
            self,
            corner_radius=12,
            fg_color=COLOR_BG_SECONDARY,
            border_width=1,
            border_color=COLOR_BORDER,
        )
        self.installed_panel.grid(row=0, column=0, sticky="nsew", padx=(16, 10), pady=16)
        self.installed_panel.grid_columnconfigure(0, weight=1)

        self.installed_title = ctk.CTkLabel(
            self.installed_panel,
            text="Установленные",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
        )
        self.installed_title.grid(row=0, column=0, padx=16, pady=(16, 10), sticky="w")

        self.installed_scroll = ctk.CTkScrollableFrame(
            self.installed_panel, corner_radius=10, fg_color=COLOR_BG_TERTIARY
        )
        self.installed_scroll.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self.installed_scroll.grid_columnconfigure(0, weight=1)
        # Невидимые карточки не строятся — список установленного открывается мгновенно
        self._installed_pending = []

        self.content_panel = ctk.CTkFrame(
            self,
            corner_radius=12,
            fg_color=COLOR_BG_SECONDARY,
            border_width=1,
            border_color=COLOR_BORDER,
        )
        self.content_panel.grid(row=0, column=1, sticky="nsew", padx=(10, 16), pady=16)
        self.content_panel.grid_columnconfigure(0, weight=1)
        self.content_panel.grid_rowconfigure(1, weight=1)

        self.topbar = ctk.CTkFrame(
            self.content_panel,
            corner_radius=10,
            fg_color=COLOR_BG_TERTIARY,
            border_width=1,
            border_color=COLOR_BORDER,
        )
        self.topbar.grid(row=0, column=0, sticky="ew", padx=12, pady=12)
        self.topbar.grid_columnconfigure(0, weight=1)

        self.search_var = ctk.StringVar(value="")
        self.search_entry = ctk.CTkEntry(
            self.topbar,
            width=560,
            height=36,
            textvariable=self.search_var,
            placeholder_text="Поиск по названию...",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            fg_color=COLOR_BG_SECONDARY,
            border_color=COLOR_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
            corner_radius=8,
        )
        self.search_entry.grid(row=0, column=0, padx=(12, 8), pady=10, sticky="ew")

        self.search_button = ctk.CTkButton(
            self.topbar,
            text="НАЙТИ",
            width=100,
            height=34,
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            fg_color=COLOR_BUTTON,
            hover_color=COLOR_BUTTON_HOVER,
            text_color="#000000",
            corner_radius=8,
            command=self.refresh_results,
        )
        self.search_button.grid(row=0, column=1, padx=(0, 12), pady=10)

        self.type_switch = ctk.CTkSegmentedButton(
            self.topbar,
            values=["Моды", "Ресурсы", "Шейдеры"],
            command=self.change_type,
            selected_color=COLOR_ACCENT_MUTED,
            selected_hover_color=COLOR_BUTTON,
            unselected_color=COLOR_BG_SECONDARY,
            unselected_hover_color=COLOR_BG_SECONDARY,
            fg_color=COLOR_BG_SECONDARY,
            text_color=COLOR_TEXT_SECONDARY,
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
        )
        self.type_switch.grid(row=1, column=0, columnspan=2, padx=12, pady=(0, 10), sticky="ew")
        self.type_switch.set("Моды")

        self.status_label = ctk.CTkLabel(
            self.topbar,
            text="Готово",
            font=ctk.CTkFont(family="Segoe UI", size=9),
            text_color=COLOR_TEXT_SECONDARY,
        )
        self.status_label.grid(row=2, column=0, columnspan=2, padx=12, pady=(0, 10), sticky="w")

        self.results_scroll = ctk.CTkScrollableFrame(
            self.content_panel, corner_radius=10, fg_color=COLOR_BG_TERTIARY
        )
        self.results_scroll.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        self.results_scroll.grid_columnconfigure(0, weight=1)

        # Shortcut: Enter в поле поиска
        self.search_entry.bind("<Return>", lambda event: self.refresh_results())

        # Первый поиск — только при открытии вкладки (см. app.show_tab), чтобы старт
        # лаунчера не зависел от сети
        self.status_label.configure(
            text="Откройте вкладку с контентом для поиска", text_color=COLOR_TEXT_SECONDARY
        )

    def on_show(self):
        """Вызывается при открытии вкладки: первый поиск и список установленного — один раз."""
        if not self._loaded:
            self._loaded = True
            self.reload_installed_mods()
            self.refresh_results()

    def change_type(self, value):
        """Переключение между модами, ресурс-паками и шейдерами."""
        project_type = {"Моды": "mod", "Ресурсы": "resourcepack"}.get(value, "shader")
        if project_type == self.project_type:
            return
        self.project_type = project_type
        self.reload_installed_mods()
        self.refresh_results()

    @property
    def target_directory(self):
        return get_project_target_dir(self.project_type)

    def reload_installed_mods(self):
        """Перезагрузка списка установленных модов/ресурс-паков/шейдеров.

        Панель слева обычно свёрнута за экраном: карточки создаются порциями,
        через after(), и только если панель реально видна.
        """
        for child in self.installed_scroll.winfo_children():
            child.destroy()
        self._installed_pending = []

        if self.project_type == "mod":
            installed = get_installed_mods()
            self.installed_title.configure(text=f"📦 Модов: {len(installed)}")
        elif self.project_type == "resourcepack":
            installed = get_installed_resource_packs()
            self.installed_title.configure(text=f"🎨 Ресурсов: {len(installed)}")
        else:
            installed = get_installed_shader_packs()
            self.installed_title.configure(text=f"🌑 Шейдеров: {len(installed)}")

        if not installed:
            empty = ctk.CTkLabel(
                self.installed_scroll,
                text="📭\nПусто",
                justify="center",
                font=font(11),
                text_color=COLOR_TEXT_SECONDARY,
            )
            empty.pack(padx=12, pady=24)
            return

        self._installed_queue = list(installed)
        self._installed_total = len(installed)
        self._installed_drawn = 0
        self.after(0, self._draw_installed_chunk)

    def _draw_installed_chunk(self, chunk=8):
        queue = getattr(self, "_installed_queue", [])
        # Панель справа активно используется, а левая не помещается на экране —
        # отрисовка видимых карточек мало что даёт, рисуем всё для корректного счётчика
        for mod in queue[:chunk]:
            card = InstalledModCard(
                self.installed_scroll,
                mod,
                on_delete=self.on_delete_mod,
                fg_color=COLOR_BG_SECONDARY,
                corner_radius=10,
                border_width=1,
                border_color=COLOR_BORDER,
            )
            card.pack(fill="x", padx=6, pady=5)
        del queue[:chunk]
        if queue:
            self.after(1, self._draw_installed_chunk, chunk)

    def refresh_results(self):
        """Поиск в общем пуле потоков (без создания нового потока на каждый клик)."""
        query = self.search_var.get().strip()
        version = self.app.version_select.get() if hasattr(self.app, "version_select") else "1.21.1"
        loader = self.app.loader_select.get() if hasattr(self.app, "loader_select") else "Vanilla"
        labels = {"mod": "моды", "resourcepack": "ресурс-паки", "shader": "шейдеры"}
        self.status_label.configure(
            text=f"Поиск: {labels.get(self.project_type, self.project_type)}...",
            text_color=COLOR_TEXT_ACCENT,
        )
        self._search_token += 1
        token = self._search_token
        project_type = self.project_type
        self.app.tasks.submit(
            self._search_job,
            token,
            query,
            version,
            loader,
            project_type,
            on_done=lambda hits: self._render_if_current(token, hits),
            on_error=lambda exc: self._search_failed(token, exc),
        )

    def _search_job(self, token, query, version, loader, project_type):
        """Фоновый поток пула: поиск + версии для определения «установлено» (без сети на карточку)."""
        hits = search_modrinth_projects(
            query=query, version=version, loader=loader, limit=20, project_type=project_type
        )
        if not hits:
            return []
        versions_by_project = fetch_versions_for_hits(hits, version, loader, project_type)
        local_files = scan_local_content()
        for hit, versions in zip(hits, versions_by_project):
            hit["installed"] = is_installed(hit, versions, local_files)
            hit["best_version"] = pick_best_version(versions, version, loader, project_type)
            hit["project_type"] = project_type
        return hits

    def _render_if_current(self, token, hits):
        if token == self._search_token:
            self.render_results(hits)

    def _search_failed(self, token, exc):
        if token == self._search_token:
            self.status_label.configure(text=f"Ошибка поиска: {exc}", text_color=COLOR_DANGER)

    def render_results(self, hits):
        """Отрисовка результатов поиска (только в Tk-потоке)."""
        for child in self.results_scroll.winfo_children():
            child.destroy()

        if not hits:
            empty = ctk.CTkLabel(
                self.results_scroll,
                text="Совпадений нет. Попробуйте другой запрос.",
                font=font(11),
                text_color=COLOR_TEXT_SECONDARY,
            )
            empty.pack(padx=20, pady=40)
            self.status_label.configure(text="Поиск завершён", text_color=COLOR_TEXT_SECONDARY)
            return

        labels = {"mod": "модов", "resourcepack": "ресурс-паков", "shader": "шейдеров"}
        self._render_pending = list(hits)
        self._render_token = self._search_token
        self.status_label.configure(
            text=f"Найдено {labels.get(self.project_type, '')}: {len(hits)}",
            text_color=COLOR_TEXT_SECONDARY,
        )
        self._render_results_chunk(self._render_token)

    def _render_results_chunk(self, token, chunk_size=4):
        """Создаёт карточки небольшими порциями, не блокируя интерфейс."""
        if token != self._search_token:
            return

        labels = {"mod": "модов", "resourcepack": "ресурс-паков", "shader": "шейдеров"}
        projects = self._render_pending[:chunk_size]
        del self._render_pending[:chunk_size]
        for project in projects:
            card = card_frame(self.results_scroll)
            card.pack(fill="x", padx=8, pady=6)
            card.grid_columnconfigure(1, weight=1)

            icon_url = project.get("icon_url") or project.get("thumbnail")
            image_label = ctk.CTkLabel(
                card,
                text="",
                width=64,
                height=64,
                fg_color=COLOR_BORDER,
                text_color=COLOR_TEXT_SECONDARY,
                corner_radius=8,
            )
            image_label.grid(row=0, column=0, rowspan=3, padx=(10, 10), pady=10, sticky="n")
            if icon_url:
                if self._thumbs is not None:
                    self._thumbs.load(icon_url, image_label, owner=card)
                else:
                    threading.Thread(
                        target=self._load_thumbnail_async, args=(icon_url, image_label), daemon=True
                    ).start()

            title = project.get("title") or project.get("slug") or "Unknown"
            title_label = ctk.CTkLabel(
                card, text=title, font=font(12, "bold"), text_color=COLOR_TEXT_PRIMARY, anchor="w"
            )
            title_label.grid(row=0, column=1, padx=(0, 12), pady=(10, 2), sticky="ew")

            summary = (project.get("description") or "Без описания").strip()
            if len(summary) > 150:
                summary = summary[:147] + "..."
            info_label = ctk.CTkLabel(
                card,
                text=summary,
                font=font(9),
                text_color=COLOR_TEXT_SECONDARY,
                anchor="w",
                justify="left",
                wraplength=500,
            )
            info_label.grid(row=1, column=1, padx=(0, 12), pady=(0, 6), sticky="ew")

            categories = (project.get("categories") or [])[:2]
            category_text = (
                ", ".join(categories) if categories else labels.get(self.project_type, "")
            )
            meta_line = ctk.CTkLabel(
                card,
                text=f"📥 {project.get('downloads', 0):,}  •  {category_text}",
                font=font(8),
                text_color=COLOR_ACCENT_MUTED,
            )
            meta_line.grid(row=2, column=1, padx=(0, 0), pady=(0, 10), sticky="w")

            installed = bool(project.get("installed"))
            install_button = ctk.CTkButton(
                card,
                text="Установлено" if installed else "Установить",
                width=110,
                height=30,
                font=font(10, "bold"),
                fg_color=COLOR_ACCENT_MUTED if installed else COLOR_BUTTON,
                hover_color=COLOR_BUTTON_HOVER,
                text_color=COLOR_TEXT_PRIMARY if installed else "#000000",
                corner_radius=8,
                command=lambda selected=project: self.install_project(selected),
            )
            install_button.grid(row=0, column=2, rowspan=3, padx=(0, 12), pady=10, sticky="e")
            card._install_button = install_button

        if self._render_pending:
            self.after(1, self._render_results_chunk, token, chunk_size)

    def install_project(self, project):
        slug = project.get("slug") or project.get("project_id")
        if not slug:
            self.status_label.configure(
                text="Не удалось определить объект", text_color=COLOR_DANGER
            )
            return

        project_type = project.get("project_type") or self.project_type
        version = self.app.version_select.get() if hasattr(self.app, "version_select") else "1.21.1"
        loader = self.app.loader_select.get() if hasattr(self.app, "loader_select") else "Vanilla"
        title = project.get("title") or slug

        self.status_label.configure(text=f"Установка {title}...", text_color=COLOR_TEXT_ACCENT)
        self.app.tasks.submit(
            install_modrinth_mod,
            slug,
            version,
            loader,
            self._status_callback,
            project_type,
            project.get("best_version"),
            on_done=lambda _path: self._installed(slug, title),
            on_error=lambda exc: self.status_label.configure(
                text=f"Ошибка установки: {exc}", text_color=COLOR_DANGER
            ),
        )

    def _installed(self, slug, title):
        self.status_label.configure(text=f"✔ {title} установлен", text_color=COLOR_SUCCESS)
        invalidate_local_cache()
        for child in self.results_scroll.winfo_children():
            button = getattr(child, "_install_button", None)
            if button is not None and button.cget("text") == "Установить":
                button.configure(
                    text="Установлено", fg_color=COLOR_ACCENT_MUTED, text_color=COLOR_TEXT_PRIMARY
                )
        self.reload_installed_mods()

    def _status_callback(self, text):
        """Вызывается из фонового потока установки — переносим в Tk."""
        self.app.tasks.call_in_ui(
            lambda: self.status_label.configure(text=text, text_color=COLOR_TEXT_ACCENT)
        )

    def on_delete_mod(self, mod_name):
        try:
            target_dir = self.target_directory
            mod_path = os.path.join(target_dir, mod_name)
            if os.path.exists(mod_path):
                os.remove(mod_path)
                invalidate_local_cache()
                self.reload_installed_mods()
                self.status_label.configure(text=f"✔️ {mod_name} удален", text_color=COLOR_SUCCESS)
        except Exception as exc:
            self.status_label.configure(text=f"❌ Ошибка удаления: {exc}", text_color=COLOR_DANGER)


class SettingsPanel(ctk.CTkFrame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.configure(fg_color=COLOR_BG_MAIN)
        self.grid_columnconfigure(0, weight=1)

        title = ctk.CTkLabel(
            self,
            text="⚙️  Настройки лаунчера",
            font=ctk.CTkFont(family="Segoe UI", size=22, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
        )
        title.grid(row=0, column=0, sticky="w", padx=16, pady=(14, 18))

        info = ctk.CTkFrame(
            self,
            corner_radius=12,
            fg_color=COLOR_BG_SECONDARY,
            border_width=1,
            border_color=COLOR_BORDER,
        )
        info.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 16))
        info.grid_columnconfigure(0, weight=1)

        self.jvm_args_var = ctk.StringVar(
            value=getattr(
                self.app,
                "jvm_args",
                "-Xms12G -Xmx12G -XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=10 -XX:+UnlockExperimentalVMOptions -XX:+DisableExplicitGC -XX:+AlwaysPreTouch -XX:InitiatingHeapOccupancyPercent=35 -XX:G1ReservePercent=15 -XX:G1HeapRegionSize=32m -XX:SurvivorRatio=32 -XX:+PerfDisableSharedMem -XX:MaxTenuringThreshold=1",
            )
        )
        self.app.jvm_args_var = self.jvm_args_var

        label = ctk.CTkLabel(
            info,
            text="JVM аргументы",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
        )
        label.grid(row=0, column=0, sticky="w", padx=14, pady=(12, 8))

        jvm_args_entry = ctk.CTkEntry(
            info,
            textvariable=self.jvm_args_var,
            placeholder_text="-Xms12G -Xmx12G -XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=10 -XX:+UnlockExperimentalVMOptions -XX:+DisableExplicitGC -XX:+AlwaysPreTouch -XX:InitiatingHeapOccupancyPercent=35 -XX:G1ReservePercent=15 -XX:G1HeapRegionSize=32m -XX:SurvivorRatio=32 -XX:+PerfDisableSharedMem -XX:MaxTenuringThreshold=1",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            fg_color=COLOR_BG_TERTIARY,
            border_color=COLOR_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
            corner_radius=8,
        )
        jvm_args_entry.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 14))

        self.fullscreen_var = ctk.BooleanVar(
            value=bool(getattr(self.app, "fullscreen_mode", False))
        )
        self.auto_copy_var = ctk.BooleanVar(
            value=bool(getattr(self.app, "auto_copy_local_mods", True))
        )
        self.keep_open_var = ctk.BooleanVar(
            value=bool(getattr(self.app, "keep_launcher_open", False))
        )
        self.game_dir_var = ctk.StringVar(
            value=getattr(self.app, "game_directory", os.path.abspath(".minecraft_game"))
        )
        self.java_path_var = ctk.StringVar(value=getattr(self.app, "java_path", ""))

        settings_grid = ctk.CTkFrame(info, fg_color="transparent")
        settings_grid.grid(row=2, column=0, padx=14, pady=(0, 10), sticky="ew")
        settings_grid.grid_columnconfigure(2, weight=1)

        ctk.CTkCheckBox(
            settings_grid,
            text="Полный экран при запуске",
            variable=self.fullscreen_var,
            onvalue=True,
            offvalue=False,
            fg_color=COLOR_BUTTON,
            hover_color=COLOR_BUTTON_HOVER,
            text_color=COLOR_TEXT_PRIMARY,
        ).grid(row=0, column=0, sticky="w", pady=4)
        ctk.CTkCheckBox(
            settings_grid,
            text="Авто-копирование локальных модов",
            variable=self.auto_copy_var,
            onvalue=True,
            offvalue=False,
            fg_color=COLOR_BUTTON,
            hover_color=COLOR_BUTTON_HOVER,
            text_color=COLOR_TEXT_PRIMARY,
        ).grid(row=1, column=0, sticky="w", pady=4)
        ctk.CTkCheckBox(
            settings_grid,
            text="Оставлять лаунчер открытым после игры",
            variable=self.keep_open_var,
            onvalue=True,
            offvalue=False,
            fg_color=COLOR_BUTTON,
            hover_color=COLOR_BUTTON_HOVER,
            text_color=COLOR_TEXT_PRIMARY,
        ).grid(row=2, column=0, sticky="w", pady=4)

        ctk.CTkLabel(
            settings_grid,
            text="Путь к игре:",
            text_color=COLOR_TEXT_PRIMARY,
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
        ).grid(row=0, column=1, sticky="w", padx=(24, 8), pady=4)
        ctk.CTkEntry(
            settings_grid,
            textvariable=self.game_dir_var,
            fg_color=COLOR_BG_TERTIARY,
            border_color=COLOR_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
        ).grid(row=0, column=2, sticky="ew", padx=(0, 0), pady=4)

        ctk.CTkLabel(
            settings_grid,
            text="Java path:",
            text_color=COLOR_TEXT_PRIMARY,
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
        ).grid(row=1, column=1, sticky="w", padx=(24, 8), pady=4)
        ctk.CTkEntry(
            settings_grid,
            textvariable=self.java_path_var,
            fg_color=COLOR_BG_TERTIARY,
            border_color=COLOR_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
        ).grid(row=1, column=2, sticky="ew", padx=(0, 0), pady=4)

        save_button = ctk.CTkButton(
            info,
            text="Сохранить настройки",
            fg_color=COLOR_BUTTON,
            hover_color=COLOR_BUTTON_HOVER,
            text_color="#000000",
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
            corner_radius=8,
            command=self.save_settings,
        )
        save_button.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 14))

        note_frame = ctk.CTkFrame(
            self,
            corner_radius=12,
            fg_color=COLOR_BG_SECONDARY,
            border_width=1,
            border_color=COLOR_BORDER,
        )
        note_frame.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 0))
        note_frame.grid_columnconfigure(0, weight=1)

        note = ctk.CTkLabel(
            note_frame,
            text="Информация:\n"
            "• Моды, ресурсы и шейдеры доступны через Modrinth\n"
            "• Зависимости устанавливаются автоматически\n"
            "• Локальные моды можно копировать при запуске",
            justify="left",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color=COLOR_TEXT_SECONDARY,
        )
        note.grid(row=0, column=0, sticky="w", padx=14, pady=12)

    def save_settings(self):
        username = getattr(self.app, "name_var", None)
        username_value = (
            username.get()
            if username
            else (self.app.user_name.cget("text") if hasattr(self.app, "user_name") else "Player")
        )
        version_value = (
            self.app.version_select.get() if hasattr(self.app, "version_select") else "1.21.1"
        )
        loader_value = (
            self.app.loader_select.get() if hasattr(self.app, "loader_select") else "Vanilla"
        )

        save_data(
            username_value,
            version_value,
            loader_value,
            jvm_args=self.jvm_args_var.get(),
            fullscreen=self.fullscreen_var.get(),
            auto_copy_local_mods=self.auto_copy_var.get(),
            keep_launcher_open=self.keep_open_var.get(),
            game_directory=self.game_dir_var.get(),
            java_path=self.java_path_var.get(),
        )
        self.app.jvm_args = self.jvm_args_var.get()
        self.app.fullscreen_mode = self.fullscreen_var.get()
        self.app.auto_copy_local_mods = self.auto_copy_var.get()
        self.app.keep_launcher_open = self.keep_open_var.get()
        self.app.game_directory = self.game_dir_var.get()
        self.app.java_path = self.java_path_var.get()
        self.app.update_status("Настройки сохранены")


class LauncherAuthApp(ctk.CTk):

    def _on_close(self):
        """Закрытие окна: останавливаем фоновые пулы и только потом Tk."""
        browser = self.__dict__.get("mods_tab")
        thumbs = getattr(browser, "_thumbs", None) if browser is not None else None
        if thumbs is not None:
            thumbs.shutdown()
        tasks = self.__dict__.get("tasks")
        if tasks is not None:
            tasks.shutdown()
        try:
            self.destroy()
        except Exception:  # окно уже закрыто (например, через quit из кода)
            pass

    def __init__(self):
        super().__init__()
        self.tasks = BackgroundTasks(self)

        saved = load_saved_data()
        self.jvm_args = saved.get(
            "jvm_args",
            "-Xms12G -Xmx12G -XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=10 -XX:+UnlockExperimentalVMOptions -XX:+DisableExplicitGC -XX:+AlwaysPreTouch -XX:InitiatingHeapOccupancyPercent=35 -XX:G1ReservePercent=15 -XX:G1HeapRegionSize=32m -XX:SurvivorRatio=32 -XX:+PerfDisableSharedMem -XX:MaxTenuringThreshold=1",
        )
        self.fullscreen_mode = bool(saved.get("fullscreen", False))
        self.auto_copy_local_mods = bool(saved.get("auto_copy_local_mods", True))
        self.keep_launcher_open = bool(saved.get("keep_launcher_open", False))
        self.game_directory = saved.get("game_directory", os.path.abspath(".minecraft_game"))
        self.java_path = saved.get("java_path", "")

        self.title("ZeroClient Minecraft Launcher")
        self.geometry("1500x900")
        self.minsize(1200, 720)
        if self.fullscreen_mode:
            self.attributes("-fullscreen", True)

        try:
            self.state("zoomed")
        except:
            self.state("normal")

        self.bind(
            "<Escape>",
            lambda event: (
                self.attributes("-fullscreen", False) if self.attributes("-fullscreen") else None
            ),
        )
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.main_frame = ctk.CTkFrame(
            self, corner_radius=0, fg_color=COLOR_BG_MAIN, border_width=0
        )
        self.main_frame.pack(fill="both", expand=True)
        self.main_frame.grid_columnconfigure(0, minsize=96, weight=0)
        self.main_frame.grid_columnconfigure(1, weight=1)
        self.main_frame.grid_rowconfigure(0, weight=1)

        self.sidebar = ctk.CTkFrame(
            self.main_frame,
            corner_radius=0,
            fg_color=COLOR_BG_SECONDARY,
            border_width=0,
            border_color=COLOR_BORDER,
        )
        self.sidebar.grid(row=0, column=0, sticky="nsew", padx=0, pady=0)
        self.sidebar.grid_columnconfigure(0, weight=1)

        self.content_area = ctk.CTkFrame(self.main_frame, corner_radius=0, fg_color=COLOR_BG_MAIN)
        self.content_area.grid(row=0, column=1, sticky="nsew", padx=0, pady=0)
        self.content_area.grid_columnconfigure(0, weight=1)
        self.content_area.grid_rowconfigure(0, weight=1)

        self.tabs = {}
        self.current_tab = None
        self.nav_buttons = {}
        self.nav_items = {}
        self.nav_captions = {}

        self.launch_tab = ctk.CTkFrame(self.content_area, corner_radius=0, fg_color=COLOR_BG_MAIN)
        self.launch_tab.grid(row=0, column=0, sticky="nsew")
        self.tabs["launcher"] = self.launch_tab
        self.build_launcher_tab(saved)

        self.tab_factories = {
            "mods": lambda: ModBrowserPanel(self.content_area, self),
            "settings": lambda: SettingsPanel(self.content_area, self),
        }

        self.sidebar_title = ctk.CTkLabel(
            self.sidebar,
            text="ZeroClient",
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
        )
        self.sidebar_title.grid(row=0, column=0, padx=14, pady=(18, 16), sticky="w")

        self.create_nav_button("🎮", "Игра", "launcher")
        self.create_nav_button("🧩", "Моды", "mods")
        self.create_nav_button("⚙", "Настройки", "settings")
        self.nav_indicator = ctk.CTkFrame(
            self.sidebar,
            width=4,
            height=30,
            corner_radius=2,
            fg_color=COLOR_BUTTON,
        )
        self.nav_indicator.place(x=6, y=0)

        self.accounts = load_account_list()
        if saved["username"] and saved["username"] not in self.accounts:
            self.accounts.insert(0, saved["username"])
        if not self.accounts:
            self.accounts = [saved["username"] or "Player"]

        self.show_tab("launcher")

    def switch_account(self, value):
        """Переключение между аккаунтами."""
        value = (value or "").strip()
        if not value:
            return
        self.name_var.set(value)
        self.user_name.configure(text=value)
        save_data(
            value,
            self.version_select.get(),
            self.loader_select.get(),
            jvm_args=getattr(
                self,
                "jvm_args",
                "-Xms12G -Xmx12G -XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=10 -XX:+UnlockExperimentalVMOptions -XX:+DisableExplicitGC -XX:+AlwaysPreTouch -XX:InitiatingHeapOccupancyPercent=35 -XX:G1ReservePercent=15 -XX:G1HeapRegionSize=32m -XX:SurvivorRatio=32 -XX:+PerfDisableSharedMem -XX:MaxTenuringThreshold=1",
            ),
            fullscreen=getattr(self, "fullscreen_mode", False),
            auto_copy_local_mods=getattr(self, "auto_copy_local_mods", True),
            keep_launcher_open=getattr(self, "keep_launcher_open", False),
            game_directory=getattr(self, "game_directory", os.path.abspath(".minecraft_game")),
            java_path=getattr(self, "java_path", ""),
        )
        self.accounts = load_account_list()
        if value not in self.accounts:
            self.accounts.insert(0, value)
            save_account_list(self.accounts)
        self.account_var.set(value)
        self.account_select.configure(values=self.accounts)

    def build_launcher_tab(self, saved):
        """Построение вкладки запуска игры."""
        self.launch_tab.grid_columnconfigure(0, weight=1)
        self.launch_tab.grid_rowconfigure(0, weight=0)

        saved_username = saved["username"] or "Player"
        self.user_card = ctk.CTkFrame(
            self.launch_tab,
            corner_radius=12,
            fg_color=COLOR_BG_SECONDARY,
            border_width=1,
            border_color=COLOR_BORDER,
            width=380,
        )
        self.user_card.grid(row=0, column=0, pady=(20, 12), padx=20)
        self.user_card.grid_columnconfigure(0, weight=1)

        self.user_name = ctk.CTkLabel(
            self.user_card,
            text=saved_username,
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
            text_color=COLOR_TEXT_PRIMARY,
        )
        self.user_name.grid(row=0, column=0, padx=12, pady=(12, 4), sticky="w")

        self.user_meta = ctk.CTkLabel(
            self.user_card,
            text=f"{saved['version']} • {saved['loader']}",
            font=ctk.CTkFont(family="Segoe UI", size=10),
            text_color=COLOR_TEXT_SECONDARY,
        )
        self.user_meta.grid(row=1, column=0, padx=12, pady=(0, 10), sticky="w")

        self.accounts = load_account_list()
        if saved_username and saved_username not in self.accounts:
            self.accounts.insert(0, saved_username)
        if not self.accounts:
            self.accounts = [saved_username]

        self.account_var = ctk.StringVar(value=(saved_username or self.accounts[0]))
        self.account_select = ctk.CTkComboBox(
            self.user_card,
            values=self.accounts,
            variable=self.account_var,
            command=self.switch_account,
            state="readonly",
            fg_color=COLOR_BG_TERTIARY,
            border_color=COLOR_BORDER,
            button_color=COLOR_BORDER,
            button_hover_color=COLOR_ACCENT_MUTED,
            text_color=COLOR_TEXT_PRIMARY,
            font=ctk.CTkFont(family="Segoe UI", size=11),
        )
        self.account_select.grid(row=2, column=0, padx=12, pady=(0, 12), sticky="ew")

        title_label = ctk.CTkLabel(
            self.launch_tab,
            text="🎮",
            font=ctk.CTkFont(family="Segoe UI Emoji", size=48),
            text_color=COLOR_TEXT_PRIMARY,
        )
        title_label.grid(row=1, column=0, pady=(4, 8), sticky="n")

        self.name_var = ctk.StringVar(value=saved["username"])
        self.name_var.trace_add("write", self.validate_nickname)

        self.entry_nickname = ctk.CTkEntry(
            self.launch_tab,
            width=380,
            height=50,
            textvariable=self.name_var,
            placeholder_text="Никнейм",
            font=ctk.CTkFont(family="Segoe UI", size=14, weight="bold"),
            fg_color=COLOR_BG_TERTIARY,
            border_color=COLOR_BORDER,
            text_color=COLOR_TEXT_PRIMARY,
            corner_radius=10,
            placeholder_text_color=COLOR_TEXT_SECONDARY,
        )
        self.entry_nickname.grid(row=2, column=0, pady=10)

        self.loader_label = ctk.CTkLabel(
            self.launch_tab,
            text="Загрузчик",
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
            text_color=COLOR_TEXT_SECONDARY,
        )
        self.loader_label.grid(row=3, column=0, pady=(12, 4))

        self.loader_list = ["Vanilla", "Fabric", "Forge"]
        self.loader_select = ctk.CTkComboBox(
            self.launch_tab,
            width=380,
            height=44,
            values=self.loader_list,
            state="readonly",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            fg_color=COLOR_BG_TERTIARY,
            border_color=COLOR_BORDER,
            button_color=COLOR_BORDER,
            button_hover_color=COLOR_ACCENT_MUTED,
            text_color=COLOR_TEXT_PRIMARY,
            corner_radius=10,
        )
        if saved["loader"] in self.loader_list:
            self.loader_select.set(saved["loader"])
        else:
            self.loader_select.set(self.loader_list[0])
        self.loader_select.grid(row=4, column=0, pady=(0, 8))

        self.version_label = ctk.CTkLabel(
            self.launch_tab,
            text="Версия игры",
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
            text_color=COLOR_TEXT_SECONDARY,
        )
        self.version_label.grid(row=5, column=0, pady=(8, 4))

        self.versions_list = get_clean_version_list()
        self.version_select = ctk.CTkComboBox(
            self.launch_tab,
            width=380,
            height=44,
            values=self.versions_list,
            state="readonly",
            font=ctk.CTkFont(family="Segoe UI", size=11, weight="bold"),
            fg_color=COLOR_BG_TERTIARY,
            border_color=COLOR_BORDER,
            button_color=COLOR_BORDER,
            button_hover_color=COLOR_ACCENT_MUTED,
            text_color=COLOR_TEXT_PRIMARY,
            corner_radius=10,
        )
        if saved["version"] in self.versions_list:
            self.version_select.set(saved["version"])
        else:
            self.version_select.set(self.versions_list[0] if self.versions_list else "")
        self.version_select.grid(row=6, column=0, pady=(0, 4))

        self.info_label = ctk.CTkLabel(
            self.launch_tab,
            text="Готов к запуску",
            font=ctk.CTkFont(family="Segoe UI", size=10, weight="bold"),
            text_color=COLOR_TEXT_SECONDARY,
        )
        self.info_label.grid(row=7, column=0, pady=(16, 12))

        # Кнопка запуска
        self.btn_launch = ctk.CTkButton(
            self.launch_tab,
            text="▶  ИГРАТЬ",
            width=380,
            height=62,
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
            fg_color=COLOR_BUTTON,
            hover_color=COLOR_BUTTON_HOVER,
            text_color="#000000",
            corner_radius=12,
            command=self.on_launch_click,
        )
        self.btn_launch.grid(row=8, column=0, pady=12)

        self.validate_nickname()

    def create_nav_button(self, icon, label, tab_name):
        """Создание кнопки навигации с крупной иконкой и короткой подписью."""
        row = len(self.nav_buttons) + 1
        item = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        item.grid(row=row, column=0, padx=10, pady=8, sticky="ew")
        item.grid_columnconfigure(0, weight=1)
        btn = ctk.CTkButton(
            item,
            text=icon,
            width=64,
            height=54,
            font=ctk.CTkFont(family="Segoe UI Emoji", size=28),
            fg_color=COLOR_BG_SECONDARY,
            hover_color=COLOR_BG_TERTIARY,
            text_color=COLOR_TEXT_PRIMARY,
            corner_radius=12,
            command=lambda: self.show_tab(tab_name),
        )
        btn.grid(row=0, column=0, pady=(0, 2))
        caption = ctk.CTkLabel(
            item,
            text=label,
            font=ctk.CTkFont(family="Segoe UI", size=9),
            text_color=COLOR_TEXT_SECONDARY,
        )
        caption.grid(row=1, column=0, pady=(0, 2))
        btn.bind(
            "<Enter>",
            lambda event, widget=btn: animate_color_transition(widget, COLOR_BG_TERTIARY, 10, 12),
        )
        btn.bind(
            "<Leave>",
            lambda event, widget=btn, key=tab_name: animate_color_transition(
                widget,
                COLOR_BG_TERTIARY if key == self.current_tab else COLOR_BG_SECONDARY,
                10,
                12,
            ),
        )
        self.nav_buttons[tab_name] = btn
        self.nav_items[tab_name] = item
        self.nav_captions[tab_name] = caption

    def show_tab(self, tab_name):
        """Показывает вкладку, создавая её только при первом открытии."""
        frame = self.tabs.get(tab_name)
        if frame is None:
            factory = self.tab_factories.get(tab_name)
            if factory is None:
                return
            frame = factory()
            frame.grid(row=0, column=0, sticky="nsew")
            self.tabs[tab_name] = frame
            setattr(self, f"{tab_name}_tab", frame)

        for key, frame in self.tabs.items():
            if key == tab_name:
                frame.grid()
            else:
                frame.grid_remove()

        for key, btn in self.nav_buttons.items():
            active = key == tab_name
            btn.configure(
                hover_color=COLOR_BG_TERTIARY,
                text_color=COLOR_TEXT_PRIMARY if active else COLOR_TEXT_SECONDARY,
            )
            self.nav_captions[key].configure(
                text_color=COLOR_TEXT_PRIMARY if active else COLOR_TEXT_SECONDARY
            )
            animate_color_transition(
                btn,
                COLOR_BG_TERTIARY if active else COLOR_BG_SECONDARY,
                12,
                10,
            )

        self.current_tab = tab_name
        self.after_idle(self._animate_nav_indicator, tab_name)
        on_show = getattr(frame, "on_show", None)
        if on_show is not None:
            on_show()

    def _animate_nav_indicator(self, tab_name):
        item = self.nav_items.get(tab_name)
        if item is None or not self.nav_indicator.winfo_exists():
            return
        target_y = (
            item.winfo_y() + (item.winfo_height() - self.nav_indicator.winfo_reqheight()) // 2
        )
        animate_position_transition(self.nav_indicator, target_y)

    def validate_nickname(self, *args):
        """Валидация никнейма."""
        text = self.name_var.get()
        filtered_text = "".join([char for char in text if char.isalnum() or char == "_"])
        if len(filtered_text) > 16:
            filtered_text = filtered_text[:16]
        if text != filtered_text:
            self.name_var.set(filtered_text)

        if len(filtered_text) >= 3:
            self.entry_nickname.configure(border_color=COLOR_BUTTON)
            self.info_label.configure(text="Конфигурация валидна", text_color=COLOR_TEXT_ACCENT)
        else:
            self.entry_nickname.configure(border_color=COLOR_BORDER)
            self.info_label.configure(
                text=f"Минимум 3 символа ({len(filtered_text)}/16)", text_color=COLOR_TEXT_SECONDARY
            )

    def update_status(self, text):
        """Обновление статуса."""
        self.info_label.configure(text=text, text_color=COLOR_TEXT_ACCENT)

    def on_launch_click(self):
        """Обработка клика на кнопку запуска."""
        username = self.name_var.get().strip()
        selected_version = self.version_select.get()
        selected_loader = self.loader_select.get()

        if len(username) < 3:
            self.info_label.configure(
                text="Никнейм должен быть минимум 3 символа", text_color="#f85149"
            )
            return

        save_data(username, selected_version, selected_loader)
        self.user_name.configure(text=username)
        self.user_meta.configure(text=f"{selected_version} • {selected_loader}")
        self.accounts = load_account_list()
        if username not in self.accounts:
            self.accounts.insert(0, username)
            save_account_list(self.accounts)
        self.account_var.set(username)
        self.account_select.configure(values=self.accounts)

        self.btn_launch.configure(state="disabled", text="ЗАГРУЗКА...")
        self.info_label.configure(text="Инициализация запуска...", text_color=COLOR_TEXT_ACCENT)

        threading.Thread(
            target=launch_game_process,
            args=(username, selected_version, self, selected_loader),
            daemon=True,
        ).start()
