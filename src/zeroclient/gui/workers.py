"""Фоновые задачи: пул потоков + безопасная доставка результата в Tk-поток."""

from concurrent.futures import ThreadPoolExecutor


class BackgroundTasks:
    """Общий пул потоков для сети и диска.

    Один пул на приложение: новые поисковые запросы не создают новые потоки,
    а `call_in_ui` гарантирует, что виджеты трогает только главный поток Tk.
    """

    def __init__(self, app, workers=8):
        self.app = app
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="launcher")

    def submit(self, fn, *args, on_done=None, on_error=None):
        future = self._pool.submit(fn, *args)

        def _finished(fut):
            try:
                result = fut.result()
            except Exception as exc:  # noqa: BLE001 — ошибка уходит в UI
                if on_error:
                    self.call_in_ui(on_error, exc)
                return
            if on_done:
                self.call_in_ui(on_done, result)

        future.add_done_callback(_finished)
        return future

    def call_in_ui(self, fn, *args):
        """Выполнить fn в главном потоке (если окно уже закрыто — молча выходим)."""
        try:
            self.app.after(0, fn, *args)
        except Exception:
            pass

    def shutdown(self):
        self._pool.shutdown(wait=False, cancel_futures=True)
