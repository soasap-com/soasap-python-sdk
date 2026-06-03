from __future__ import annotations

import copy
import threading
from typing import TypeVar

from soasap.internal.disk_write_coalescer import DiskWriteCoalescer
from soasap.internal.file_cache import FileCacheService
from soasap.internal.flag_snapshot import FlagSnapshot, get_invalid_payload_error, parse_flag_snapshot
from soasap.internal.sse_worker import HttpOpener, SseWorker
from soasap.types import (
    SoasapClientOptions,
    SoasapErrorHandler,
    SoasapErrorSource,
    create_error_context,
)

T = TypeVar("T")

DISK_SHUTDOWN_TIMEOUT_MS = 5000


def _normalize_options(options: SoasapClientOptions) -> SoasapClientOptions:
    if not options.api_key or not options.api_key.strip():
        raise ValueError("API key is required.")

    return SoasapClientOptions(
        api_key=options.api_key,
        base_url=options.base_url or "https://api.soasap.com",
        preload=options.preload,
        cache_directory=options.cache_directory,
        on_error=options.on_error,
    )


class SoasapClientImpl:
    """
    Thread-safe feature flags client: reads use a local reference to an immutable snapshot;
    updates replace the snapshot reference for all readers.
    """

    def __init__(
        self,
        options: SoasapClientOptions,
        *,
        http_opener: HttpOpener | None = None,
    ) -> None:
        self._options = _normalize_options(options)
        self._on_error: SoasapErrorHandler = options.on_error or (lambda _ctx: None)
        self._http_opener = http_opener
        self._file_cache = FileCacheService(self._options.api_key, self._options.cache_directory)
        self._disk_writer = DiskWriteCoalescer(self._file_cache, self._on_error)
        self._stop_event = threading.Event()
        self._current_snapshot: FlagSnapshot | None = None
        self._worker_started = False
        self._worker_thread: threading.Thread | None = None
        self._closed = False

        self._try_load_disk_cache()

        if self._options.preload:
            self._ensure_worker_started()

    def get_bool(self, flag_key: str, default_value: bool = False) -> bool:
        self._ensure_worker_started()
        snapshot = self._current_snapshot
        if snapshot is None:
            return default_value

        element = snapshot.flags.get(flag_key)
        if element is True:
            return True
        if element is False:
            return False
        return default_value

    def get_number(self, flag_key: str, default_value: float = 0) -> float:
        self._ensure_worker_started()
        snapshot = self._current_snapshot
        if snapshot is None:
            return default_value

        element = snapshot.flags.get(flag_key)
        if isinstance(element, (int, float)) and not isinstance(element, bool):
            numeric = float(element)
            if numeric == numeric and numeric not in (float("inf"), float("-inf")):
                return numeric
        return default_value

    def get_string(self, flag_key: str, default_value: str = "") -> str:
        self._ensure_worker_started()
        snapshot = self._current_snapshot
        if snapshot is None:
            return default_value

        element = snapshot.flags.get(flag_key)
        return element if isinstance(element, str) else default_value

    def get_flag(self, flag_key: str, default_value: bool = False) -> bool:
        return self.get_bool(flag_key, default_value)

    def get_json(self, flag_key: str, default_value: T | None = None) -> T | None:
        self._ensure_worker_started()
        snapshot = self._current_snapshot
        if snapshot is None:
            return default_value

        element = snapshot.flags.get(flag_key)
        if element is None:
            return default_value

        if not isinstance(element, (dict, list)):
            return default_value

        try:
            return copy.deepcopy(element)
        except Exception:
            return default_value

    def close(self, timeout: float = DISK_SHUTDOWN_TIMEOUT_MS / 1000.0) -> None:
        if self._closed:
            return

        self._closed = True
        self._stop_event.set()

        if self._worker_thread is not None:
            self._worker_thread.join(timeout=timeout)

        self._disk_writer.complete(DISK_SHUTDOWN_TIMEOUT_MS)

    def _ensure_worker_started(self) -> None:
        if self._closed or self._worker_started:
            return

        self._worker_started = True
        worker = SseWorker(
            api_key=self._options.api_key,
            base_url=self._options.base_url,
            on_error=self._on_error,
            on_payload=self._on_sse_payload,
            stop_event=self._stop_event,
            http_opener=self._http_opener,
        )
        self._worker_thread = threading.Thread(target=worker.run, daemon=True)
        self._worker_thread.start()

    def _try_load_disk_cache(self) -> None:
        try:
            json_text = self._file_cache.try_load()
            if not json_text:
                return

            snapshot = parse_flag_snapshot(json_text)
            if snapshot:
                self._current_snapshot = snapshot
        except Exception as ex:
            self._on_error(create_error_context(ex, SoasapErrorSource.DISK, False))

    def _on_sse_payload(self, json_text: str) -> None:
        snapshot = parse_flag_snapshot(json_text)
        if not snapshot:
            self._on_error(create_error_context(get_invalid_payload_error(), SoasapErrorSource.PARSER, False))
            return

        self._current_snapshot = snapshot
        self._disk_writer.enqueue(json_text)
