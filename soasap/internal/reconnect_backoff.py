from __future__ import annotations

import random

_DELAYS_SECONDS = [1, 2, 5, 10, 30]


class ReconnectBackoff:
    """Exponential reconnect delays with jitter to avoid thundering herd."""

    def __init__(self) -> None:
        self._attempt = 0

    def reset(self) -> None:
        self._attempt = 0

    def next_delay_ms(self) -> int:
        """Return delay before the next reconnect (1s → 2s → 5s → 10s → 30s cap, ±200ms jitter)."""
        index = min(self._attempt, len(_DELAYS_SECONDS) - 1)
        self._attempt += 1

        base_ms = _DELAYS_SECONDS[index] * 1000
        jitter = random.randint(-200, 200)
        return max(0, base_ms + jitter)
