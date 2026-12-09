"""Laufende Indikatoren. Jeder kennt nur Werte, die ihm bereits uebergeben wurden."""

from __future__ import annotations

from collections import deque


class RollingMean:
    def __init__(self, window: int) -> None:
        if window < 1:
            raise ValueError("window muss >= 1 sein")
        self.window = window
        self._values: deque[float] = deque()
        self._sum = 0.0

    def update(self, value: float) -> float | None:
        self._values.append(value)
        self._sum += value
        if len(self._values) > self.window:
            self._sum -= self._values.popleft()
        return self.value

    @property
    def value(self) -> float | None:
        if len(self._values) < self.window:
            return None
        return self._sum / self.window


class RollingExtreme:
    """Hoechst- und Tiefstwert der letzten ``window`` uebergebenen Werte."""

    def __init__(self, window: int) -> None:
        if window < 1:
            raise ValueError("window muss >= 1 sein")
        self.window = window
        self._highs: deque[float] = deque(maxlen=window)
        self._lows: deque[float] = deque(maxlen=window)

    def update(self, high: float, low: float) -> None:
        self._highs.append(high)
        self._lows.append(low)

    @property
    def ready(self) -> bool:
        return len(self._highs) == self.window

    @property
    def high(self) -> float | None:
        return max(self._highs) if self.ready else None

    @property
    def low(self) -> float | None:
        return min(self._lows) if self.ready else None
