"""Асинхронная загрузка иконок Modrinth (очередью, а не потоком на каждую).

Раньше на каждый результат поиска создавался отдельный поток. Теперь иконки
качаются из общего пула (4 потока), кэшируются в памяти и мгновенно
отрисовываются при повторных запросах. Задачи выполняются в порядке LIFO:
иконки видимых карточек получают поток раньше, чем хвост списка.
"""

import io
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageOps

from ..core.config import USER_AGENT

THUMB_SIZE = (64, 64)
MAX_CACHE = 512  # ~0.5 МБ на картинку 64×64 в RGBA
_placeholder = None
_placeholder_lock = threading.Lock()


def placeholder_image(size=THUMB_SIZE):
    """Серый «пустой» значок, пока иконка не загрузилась (создаётся один раз)."""
    global _placeholder
    if _placeholder is not None:
        return _placeholder
    with _placeholder_lock:
        if _placeholder is None:
            image = Image.new("RGBA", size, (53, 56, 63, 255))
            draw = ImageDraw.Draw(image)
            draw.rectangle(
                (size[0] * 0.3, size[1] * 0.3, size[0] * 0.7, size[1] * 0.7),
                outline=(156, 163, 175, 255),
                width=3,
            )
            _placeholder = ctk.CTkImage(dark_image=image, light_image=image, size=size)
    return _placeholder


class ThumbnailLoader:
    def __init__(self, app, workers=4):
        self.app = app
        # Порядок вставки используется как LRU: повторная загрузка переносит запись в конец
        self._cache = {}
        # Пары (url, id(owner)), которые уже стоят в очереди или качаются
        self._inflight = set()
        self._lock = threading.Lock()
        self._closed = False
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="thumb")

    # --- кэш ---

    def get_cached(self, url):
        """Уже загруженная иконка по url (или None)."""
        with self._lock:
            for (cached_url, _owner), image in list(self._cache.items()):
                if cached_url == url:
                    return image
        return None

    def _touch(self, key):
        with self._lock:
            image = self._cache.get(key)
            if image is not None:
                self._cache[key] = self._cache.pop(key)
            return image

    def _remember(self, key, image):
        with self._lock:
            self._cache.pop(key, None)
            self._cache[key] = image
            while len(self._cache) > MAX_CACHE:
                self._cache.pop(next(iter(self._cache)), None)

    # --- загрузка ---

    def _download(self, url):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read()
        image = Image.open(io.BytesIO(raw)).convert("RGBA")
        image = ImageOps.fit(image, THUMB_SIZE, method=Image.Resampling.BILINEAR)
        return ctk.CTkImage(dark_image=image, light_image=image, size=THUMB_SIZE)

    def load(self, url, label, owner=None):
        """Показать изображение в label: из кэша сразу, иначе — в фоне.

        owner — карточка, которой принадлежит label. По нему отличаем
        «свой» результат от устаревшего: если label уже переиспользован
        другой карточкой, старая иконка не отрисуется.
        """
        if not url:
            return
        owner = owner if owner is not None else label
        key = (url, id(owner))
        label._thumb_owner = owner

        cached = self._touch(key)
        if cached is not None:
            self._apply({"image": cached}, owner, label, cached)
            return

        try:
            label.configure(image=placeholder_image(), text="")
        except Exception:
            return

        with self._lock:
            if key in self._inflight or self._closed:
                return
            self._inflight.add(key)
            image_holder = {}

        def _job():
            try:
                image = self._download(url)
            except Exception:
                with self._lock:
                    self._inflight.discard(key)
                return
            # Запись под lock: get_cached() итерирует dict и не должен видеть его во время изменения
            self._remember(key, image)
            image_holder["image"] = image  # ссылка живёт до вызова _apply в Tk-потоке
            try:
                self.app.after(0, self._apply, image_holder, owner, label, image)
            except Exception:
                pass

        try:
            self._pool.submit(_job)
        except RuntimeError:  # пул уже остановлен (окно закрывается)
            with self._lock:
                self._inflight.discard(key)

    @staticmethod
    def _apply(holder, owner, label, image):
        try:
            if not label.winfo_exists():
                return
            if getattr(label, "_thumb_owner", None) is not owner:
                return  # label теперь показывает другую карточку
            label._thumb_image = holder["image"]  # label держит ссылку на активное изображение
            label.configure(image=image, text="")
        except Exception:
            pass

    def shutdown(self):
        """Остановить пул: невыполненные загрузки отменяются."""
        with self._lock:
            self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
