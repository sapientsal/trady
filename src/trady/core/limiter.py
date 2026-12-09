"""Zentraler Begrenzer fuer alle Anfragen an die Boerse (Robustheit 3)."""

from __future__ import annotations

import time
from typing import Callable


class RateLimiter:
    """Token-Bucket: hoechstens ``rate`` Anfragen pro Sekunde, kurzzeitig bis zu ``burst`` auf einmal."""

    def __init__(self, rate: float, burst: int, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if rate <= 0 or burst < 1:
            raise ValueError("rate muss positiv sein, burst mindestens 1")
        self.rate, self.burst = rate, burst
        self._clock, self._sleep = clock, sleep
        self._tokens = float(burst)
        self._last = clock()
        self.waited = 0.0

    def acquire(self) -> None:
        """Blockiert, bis eine Anfrage erlaubt ist."""
        now = self._clock()
        self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate)
        self._last = now
        if self._tokens < 1:
            wait = (1 - self._tokens) / self.rate
            self.waited += wait
            self._sleep(wait)
            self._last = self._clock()
            self._tokens = 1.0
        self._tokens -= 1
