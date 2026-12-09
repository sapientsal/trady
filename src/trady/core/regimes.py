"""Marktphasen: Bulle, Baer, Seitwaerts, Chaos.

Die Einstufung einer Kerze nutzt nur Schlusskurse bis einschliesslich dieser
Kerze. Sie dient der Auswertung je Marktphase und spaeter dem Phasenfilter.
"""

from __future__ import annotations

import math
from bisect import insort
from collections import deque
from typing import Sequence

from trady.core.models import Candle, timeframe_ms

BULL, BEAR, SIDEWAYS, CHAOS, UNKNOWN = "bulle", "baer", "seitwaerts", "chaos", "unbekannt"
PHASES = (BULL, BEAR, SIDEWAYS, CHAOS, UNKNOWN)


class RegimeClassifier:
    def __init__(self, lookback: int = 30, trend_threshold: float = 0.10, chaos_factor: float = 2.0) -> None:
        if lookback < 2:
            raise ValueError("lookback muss >= 2 sein")
        self.lookback = lookback
        self.trend_threshold = trend_threshold
        self.chaos_factor = chaos_factor
        self._closes: deque[float] = deque(maxlen=lookback + 1)
        self._vols: list[float] = []     # sortiert, fuer den laufenden Median

    @classmethod
    def for_timeframe(cls, timeframe: str, days: int = 30, **kwargs) -> "RegimeClassifier":
        return cls(lookback=max(2, days * 86_400_000 // timeframe_ms(timeframe)), **kwargs)

    def update(self, close: float) -> str:
        self._closes.append(close)
        if len(self._closes) <= self.lookback:
            return UNKNOWN
        closes = list(self._closes)
        rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
        mean = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))
        # Vergleichswert ist der Median aller FRUEHEREN Schwankungen
        reference = self._vols[len(self._vols) // 2] if len(self._vols) >= self.lookback else None
        insort(self._vols, vol)
        if reference and vol > self.chaos_factor * reference:
            return CHAOS
        change = closes[-1] / closes[0] - 1
        if change > self.trend_threshold:
            return BULL
        if change < -self.trend_threshold:
            return BEAR
        return SIDEWAYS


def label_candles(candles: Sequence[Candle], timeframe: str, **kwargs) -> dict[int, str]:
    """Phase je Kerze, Schluessel ist die Schlusszeit der Kerze (ab dann ist die Phase bekannt)."""
    step = timeframe_ms(timeframe)
    clf = RegimeClassifier.for_timeframe(timeframe, **kwargs)
    return {c.ts + step: clf.update(float(c.close)) for c in candles}
