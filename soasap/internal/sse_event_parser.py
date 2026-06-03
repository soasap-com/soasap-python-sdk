from __future__ import annotations

MAX_BUFFER_CHARS = 5 * 1024 * 1024


class SseEventParser:
    """Accumulate SSE ``data:`` lines until an empty line marks the end of an event."""

    def __init__(self) -> None:
        self._buffer = ""

    def reset(self) -> None:
        self._buffer = ""

    @property
    def buffer_length(self) -> int:
        return len(self._buffer)

    def append_line(self, line: str) -> tuple[bool, bool]:
        """
        Append one line from the SSE stream (without line terminator).

        Returns ``(complete, exceeded_memory_cap)``.
        """
        if len(line) == 0:
            return True, False

        if line.startswith(":"):
            return False, False

        if line.startswith("data:"):
            payload = line[6:] if len(line) > 5 and line[5] == " " else line[5:]
            self._buffer += payload

            if len(self._buffer) > MAX_BUFFER_CHARS:
                return True, True

        return False, False

    def take_payload(self) -> str:
        """Return the concatenated ``data`` payload and clear the buffer."""
        result = self._buffer
        self._buffer = ""
        return result
