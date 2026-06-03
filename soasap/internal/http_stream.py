from __future__ import annotations

import socket
import ssl
import threading
from typing import Protocol
from urllib.parse import urlparse


class StreamReader(Protocol):
    def read(self, size: int = -1) -> bytes: ...

    def close(self) -> None: ...


class ChunkedHttpStreamReader:
    """Decode an HTTP/1.1 chunked response body from a socket (SSE-friendly)."""

    def __init__(
        self,
        sock: socket.socket,
        *,
        initial: bytes = b"",
        stop_event: threading.Event | None = None,
    ) -> None:
        self._sock = sock
        self._buffer = initial
        self._stop_event = stop_event
        self._chunk_remaining = 0
        self._finished = False

    def read(self, size: int = -1) -> bytes:
        if self._stop_event is not None and self._stop_event.is_set():
            raise InterruptedError("SSE connection aborted.")

        if size == 0:
            return b""

        if size < 0:
            parts: list[bytes] = []
            while True:
                chunk = self._read_up_to(4096)
                if not chunk:
                    break
                parts.append(chunk)
            return b"".join(parts)

        return self._read_up_to(size)

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def _read_up_to(self, size: int) -> bytes:
        result = bytearray()
        while len(result) < size:
            if self._chunk_remaining == 0:
                if self._finished:
                    break
                if not self._load_next_chunk():
                    break

            take = min(size - len(result), self._chunk_remaining)
            part = self._read_exact(take)
            if not part:
                break
            result.extend(part)
            self._chunk_remaining -= len(part)

        return bytes(result)

    def _load_next_chunk(self) -> bool:
        line = self._read_line()
        if not line:
            self._finished = True
            return False

        size_text = line.split(b";", 1)[0].strip()
        if not size_text:
            self._finished = True
            return False

        chunk_size = int(size_text, 16)
        if chunk_size == 0:
            self._consume_chunk_trailer()
            self._finished = True
            return False

        self._chunk_remaining = chunk_size
        return True

    def _consume_chunk_trailer(self) -> None:
        while True:
            line = self._read_line()
            if not line:
                break

    def _read_line(self) -> bytes:
        while b"\n" not in self._buffer:
            if not self._fill_buffer():
                return b""
        line, self._buffer = self._buffer.split(b"\n", 1)
        if line.endswith(b"\r"):
            line = line[:-1]
        return line

    def _read_exact(self, size: int) -> bytes:
        while len(self._buffer) < size:
            if not self._fill_buffer():
                break

        if not self._buffer:
            return b""

        take = min(size, len(self._buffer))
        result = self._buffer[:take]
        self._buffer = self._buffer[take:]
        return result

    def _fill_buffer(self) -> bool:
        if self._stop_event is not None and self._stop_event.is_set():
            raise InterruptedError("SSE connection aborted.")

        try:
            chunk = self._sock.recv(4096)
        except OSError:
            return False

        if not chunk:
            return False

        self._buffer += chunk
        return True


def open_http_stream(
    url: str,
    headers: dict[str, str],
    stop_event: threading.Event,
) -> tuple[int, StreamReader]:
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        raise ValueError(f"Invalid URL: {url}")

    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80

    sock = socket.create_connection((host, port))
    sock.settimeout(None)

    if parsed.scheme == "https":
        context = ssl.create_default_context()
        sock = context.wrap_socket(sock, server_hostname=host)

    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    header_lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host}" if port in (80, 443) else f"Host: {host}:{port}",
    ]
    for key, value in headers.items():
        header_lines.append(f"{key}: {value}")
    if not any(key.lower() == "connection" for key in headers):
        header_lines.append("Connection: keep-alive")
    header_lines.extend(["", ""])
    sock.sendall("\r\n".join(header_lines).encode("utf-8"))

    buffer = b""
    while b"\r\n\r\n" not in buffer:
        if stop_event.is_set():
            sock.close()
            raise InterruptedError("SSE connection aborted.")
        chunk = sock.recv(4096)
        if not chunk:
            break
        buffer += chunk

    if b"\r\n\r\n" not in buffer:
        sock.close()
        raise ConnectionError("Incomplete HTTP response headers.")

    header_bytes, body = buffer.split(b"\r\n\r\n", 1)
    header_text = header_bytes.decode("latin-1", errors="replace")
    status_line = header_text.split("\r\n", 1)[0]
    status_parts = status_line.split()
    if len(status_parts) < 2:
        sock.close()
        raise ConnectionError(f"Invalid HTTP status line: {status_line!r}")

    status = int(status_parts[1])
    is_chunked = any(line.lower().startswith("transfer-encoding:") and "chunked" in line.lower() for line in header_text.split("\r\n"))

    if is_chunked:
        reader: StreamReader = ChunkedHttpStreamReader(sock, initial=body, stop_event=stop_event)
    else:
        reader = _FixedBodyStreamReader(sock, initial=body, stop_event=stop_event)

    return status, reader


class _FixedBodyStreamReader:
    def __init__(
        self,
        sock: socket.socket,
        *,
        initial: bytes = b"",
        stop_event: threading.Event | None = None,
    ) -> None:
        self._sock = sock
        self._buffer = initial
        self._stop_event = stop_event
        self._finished = False

    def read(self, size: int = -1) -> bytes:
        if self._stop_event is not None and self._stop_event.is_set():
            raise InterruptedError("SSE connection aborted.")

        if size == 0:
            return b""

        if size < 0:
            parts = [self._buffer] if self._buffer else []
            self._buffer = b""
            while not self._finished:
                chunk = self._recv()
                if not chunk:
                    break
                parts.append(chunk)
            return b"".join(parts)

        result = bytearray()
        if self._buffer:
            take = min(size, len(self._buffer))
            result.extend(self._buffer[:take])
            self._buffer = self._buffer[take:]

        while len(result) < size and not self._finished:
            chunk = self._recv(min(4096, size - len(result)))
            if not chunk:
                break
            result.extend(chunk)

        return bytes(result)

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def _recv(self, size: int = 4096) -> bytes:
        if self._stop_event is not None and self._stop_event.is_set():
            raise InterruptedError("SSE connection aborted.")
        try:
            chunk = self._sock.recv(size)
        except OSError:
            self._finished = True
            return b""
        if not chunk:
            self._finished = True
        return chunk
