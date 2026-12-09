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


class RollingStd:
    """Mittelwert und Standardabweichung der letzten ``window`` Werte."""

    def __init__(self, window: int) -> None:
        if window < 2:
            raise ValueError("window muss >= 2 sein")
        self.window = window
        self._values: deque[float] = deque(maxlen=window)

    def update(self, value: float) -> None:
        self._values.append(value)

    @property
    def ready(self) -> bool:
        return len(self._values) == self.window

    @property
    def mean(self) -> float | None:
        return sum(self._values) / self.window if self.ready else None

    @property
    def std(self) -> float | None:
        if not self.ready:
            return None
        mean = sum(self._values) / self.window
        return (sum((v - mean) ** 2 for v in self._values) / self.window) ** 0.5


class Rsi:
    """Relative Strength Index nach Wilder."""

    def __init__(self, period: int = 14) -> None:
        if period < 2:
            raise ValueError("period muss >= 2 sein")
        self.period = period
        self._prev: float | None = None
        self._gain = 0.0
        self._loss = 0.0
        self._count = 0

    def update(self, close: float) -> float | None:
        if self._prev is not None:
            change = close - self._prev
            gain, loss = max(change, 0.0), max(-change, 0.0)
            self._count += 1
            if self._count <= self.period:
                self._gain += gain / self.period
                self._loss += loss / self.period
            else:
                self._gain = (self._gain * (self.period - 1) + gain) / self.period
                self._loss = (self._loss * (self.period - 1) + loss) / self.period
        self._prev = close
        return self.value

    @property
    def value(self) -> float | None:
        if self._count < self.period:
            return None
        if self._loss == 0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + self._gain / self._loss)


class Atr:
    """Average True Range (einfacher Durchschnitt), relativ zum Schlusskurs."""

    def __init__(self, period: int = 14) -> None:
        self._mean = RollingMean(period)
        self._prev_close: float | None = None
        self._last_close: float | None = None

    def update(self, high: float, low: float, close: float) -> float | None:
        tr = high - low
        if self._prev_close is not None:
            tr = max(tr, abs(high - self._prev_close), abs(low - self._prev_close))
        self._prev_close = self._last_close = close
        return self._mean.update(tr)

    @property
    def value(self) -> float | None:
        return self._mean.value

    @property
    def relative(self) -> float | None:
        v = self._mean.value
        return None if v is None or not self._last_close else v / self._last_close
