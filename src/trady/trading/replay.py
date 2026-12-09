"""Spielt gespeicherte Kerzen durch die Handels-Engine, als kaemen sie live an.

Damit laesst sich pruefen, dass Paper Trading und Backtest auf denselben Daten
dasselbe Ergebnis liefern.
"""

from __future__ import annotations

from trady.core.models import Candle, timeframe_ms
from trady.trading.engine import TradingEngine


class SimClock:
    """Uhr, die der Wiedergabe folgt (Sekunden)."""

    def __init__(self, start: float = 0.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t


def replay(engine: TradingEngine, timeframe: str, candles: dict[str, list[Candle]], *,
           start: int | None = None, clock: SimClock | None = None) -> int:
    """Liefert die Anzahl verarbeiteter Kerzen. Kerzen vor ``start`` dienen nur der Aufwaermphase."""
    step = timeframe_ms(timeframe)
    by_ts: dict[int, dict[str, Candle]] = {}
    for market, series in candles.items():
        for c in series:
            by_ts.setdefault(c.ts, {})[market] = c
    timeline = sorted(by_ts)
    if start is not None:
        warm = {m: [c for c in series if c.ts < start] for m, series in candles.items()}
        engine.warm_up(timeframe, warm)
        timeline = [t for t in timeline if t >= start]
    for ts in timeline:
        bars = by_ts[ts]
        if clock is not None:
            clock.t = ts / 1000
        engine.on_open(timeframe, ts, {m: c.open for m, c in bars.items()})
        if clock is not None:
            clock.t = (ts + step) / 1000
        engine.on_close(timeframe, ts, bars)
    return len(timeline)
