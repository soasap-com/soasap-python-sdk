from __future__ import annotations

import threading
import time
import urllib.error
from typing import Callable, Protocol

from soasap.internal.flag_snapshot import get_invalid_payload_error, parse_flag_snapshot
from soasap.internal.http_stream import open_http_stream
from soasap.internal.reconnect_backoff import ReconnectBackoff
from soasap.internal.sse_event_parser import MAX_BUFFER_CHARS, SseEventParser
from soasap.types import SoasapErrorHandler, SoasapErrorSource, create_error_context


class HttpResponse(Protocol):
    status: int

    def read(self, size: int = -1) -> bytes: ...

    def close(self) -> None: ...


HttpOpener = Callable[[str, dict[str, str], threading.Event], HttpResponse]


def default_http_opener(url: str, headers: dict[str, str], stop_event: threading.Event) -> HttpResponse:
    status, stream = open_http_stream(url, headers, stop_event)

    class _Response:
        def __init__(self, raw_status: int, raw_stream: HttpResponse) -> None:
            self.status = raw_status
            self._raw = raw_stream

        def read(self, size: int = -1) -> bytes:
            return self._raw.read(size)

        def close(self) -> None:
            self._raw.close()

    return _Response(status, stream)


class SseWorker:
    """Maintain a long-lived SSE connection and push JSON payloads to the client."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        on_error: SoasapErrorHandler,
        on_payload: Callable[[str], None],
        stop_event: threading.Event,
        http_opener: HttpOpener | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._on_error = on_error
        self._on_payload = on_payload
        self._stop_event = stop_event
        self._http_opener = http_opener or default_http_opener
        self._backoff = ReconnectBackoff()

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                disconnected = self._connect_and_read()
                self._backoff.reset()

                if disconnected and not self._stop_event.is_set():
                    self._delay(self._backoff.next_delay_ms())
            except InterruptedError:
                break
            except Exception as ex:
                if self._stop_event.is_set():
                    break

                if str(ex) == "SSE memory cap exceeded.":
                    self._on_error(create_error_context(ex, SoasapErrorSource.PARSER, True))
                else:
                    self._on_error(create_error_context(ex, SoasapErrorSource.NETWORK, True))

                self._delay(self._backoff.next_delay_ms())

    def _connect_and_read(self) -> bool:
        request_uri = f"{self._base_url}/api/v1/flags/live"
        headers = {
            "X-API-Key": self._api_key,
            "Accept": "text/event-stream",
            "Connection": "keep-alive",
        }

        response: HttpResponse | None = None
        try:
            response = self._http_opener(request_uri, headers, self._stop_event)
            if response.status < 200 or response.status >= 300:
                raise urllib.error.URLError(
                    f"SSE request failed: {response.status}"
                )

            parser = SseEventParser()
            buffer = ""

            while not self._stop_event.is_set():
                chunk = response.read(4096)
                if not chunk:
                    return True

                buffer += chunk.decode("utf-8", errors="replace")

                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    if line.endswith("\r"):
                        line = line[:-1]

                    complete, exceeded_memory_cap = parser.append_line(line)
                    if complete:
                        if exceeded_memory_cap:
                            self._on_error(
                                create_error_context(
                                    ValueError(
                                        f"SSE payload exceeded {MAX_BUFFER_CHARS} character limit."
                                    ),
                                    SoasapErrorSource.PARSER,
                                    True,
                                )
                            )
                            raise RuntimeError("SSE memory cap exceeded.")

                        payload = parser.take_payload()
                        if payload.strip():
                            self._process_payload(payload)
                        parser.reset()
        finally:
            if response is not None:
                try:
                    response.close()
                except OSError:
                    pass

        return False

    def _process_payload(self, payload: str) -> None:
        if not parse_flag_snapshot(payload):
            self._on_error(create_error_context(get_invalid_payload_error(), SoasapErrorSource.PARSER, False))
            return

        self._on_payload(payload)

    def _delay(self, delay_ms: int) -> None:
        end = time.monotonic() + delay_ms / 1000.0
        while time.monotonic() < end:
            if self._stop_event.wait(timeout=0.05):
                return
