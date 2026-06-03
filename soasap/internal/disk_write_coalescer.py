from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

from soasap.types import SoasapErrorHandler, SoasapErrorSource, create_error_context

if TYPE_CHECKING:
    from soasap.internal.file_cache import FileCacheService

DEBOUNCE_MS = 2500


class DiskWriteCoalescer:
    """Debounce disk writes: keep only the latest JSON and flush at most every 2.5s."""

    def __init__(
        self,
        file_cache: FileCacheService,
        on_error: SoasapErrorHandler | None = None,
    ) -> None:
        self._file_cache = file_cache
        self._on_error = on_error or (lambda _ctx: None)
        self._queue: list[str] = []
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._closed = False
        self._loop_done = threading.Event()
        self._thread = threading.Thread(target=self._disk_write_loop, daemon=True)
        self._thread.start()

    def enqueue(self, json_text: str) -> None:
        with self._condition:
            if self._closed:
                return
            self._queue.clear()
            self._queue.append(json_text)
            self._condition.notify()

    def complete(self, timeout_ms: float) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()

        self._loop_done.wait(timeout=timeout_ms / 1000.0)

    def _save(self, json_text: str) -> None:
        try:
            self._file_cache.save(json_text)
        except OSError as ex:
            self._on_error(create_error_context(ex, SoasapErrorSource.DISK, True))

    def _take_latest(self) -> str | None:
        if not self._queue:
            return None
        latest = self._queue.pop()
        while self._queue:
            latest = self._queue.pop()
        return latest

    def _wait_for_item(self) -> bool:
        while not self._queue and not self._closed:
            self._condition.wait()
        return bool(self._queue) or self._closed

    def _disk_write_loop(self) -> None:
        try:
            while True:
                with self._condition:
                    if not self._wait_for_item():
                        if self._closed:
                            break
                        continue

                    latest = self._take_latest()

                while latest is not None:
                    self._save(latest)

                    with self._condition:
                        if self._closed:
                            break

                    time.sleep(DEBOUNCE_MS / 1000.0)

                    with self._condition:
                        latest = self._take_latest()
                        while latest is not None:
                            self._save(latest)
                            latest = self._take_latest()

                with self._condition:
                    if self._closed:
                        break

            with self._condition:
                final_json = self._take_latest()
                while final_json is not None:
                    self._save(final_json)
                    final_json = self._take_latest()
        finally:
            self._loop_done.set()
