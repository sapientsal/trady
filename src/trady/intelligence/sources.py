"""Datenquellen hinter einer einheitlichen Schnittstelle (Boerse austauschbar).

``CcxtSource`` spricht die echte Boerse an (oeffentliche Marktdaten, kein Schluessel).
``SyntheticSource`` erzeugt reproduzierbare Testdaten und ist ausdruecklich als
solche gekennzeichnet (``name = "synthetic"``), damit Testdaten nie mit echten
Kursen verwechselt werden.
"""

from __future__ import annotations

import math
import random
import time
import zlib
from typing import Any, Protocol, runtime_checkable

from trady.core.models import Candle, timeframe_ms


@runtime_checkable
class CandleSource(Protocol):
    name: str
    max_limit: int

    def fetch_candles(self, market: str, timeframe: str, since: int, limit: int) -> list[Candle]:
        """Liefert bis zu ``limit`` abgeschlossene Kerzen mit ``ts >= since``, aufsteigend."""
        ...


class SourceError(RuntimeError):
    """Fehler der Datenquelle. Wird nie still verschluckt."""


class CcxtSource:
    """Kerzen ueber ccxt. Standard: Bitvavo."""

    def __init__(self, exchange_id: str = "bitvavo", *, client: Any = None, max_limit: int = 1000,
                 retries: int = 4, clock=time.time, sleep=time.sleep) -> None:
        self.name = exchange_id
        self.max_limit = max_limit
        self._retries = retries
        self._clock = clock
        self._sleep = sleep
        if client is None:
            import ccxt  # spaet importiert, damit Tests ohne Netz auskommen

            client = getattr(ccxt, exchange_id)({"enableRateLimit": True})
        self._client = client

    def fetch_candles(self, market: str, timeframe: str, since: int, limit: int) -> list[Candle]:
        limit = min(limit, self.max_limit)
        last_error: Exception | None = None
        for attempt in range(self._retries):
            try:
                rows = self._client.fetch_ohlcv(market, timeframe, since=since, limit=limit)
                break
            except Exception as exc:  # ccxt wirft viele Typen; alle werden gemeldet
                last_error = exc
                self._sleep(2 ** attempt)
        else:
            raise SourceError(f"{self.name}: Kerzen fuer {market} {timeframe} nicht ladbar: {last_error}") from last_error

        step = timeframe_ms(timeframe)
        now = int(self._clock() * 1000)
        out = []
        for row in sorted(rows, key=lambda r: r[0]):
            ts = int(row[0])
            if ts < since or ts + step > now:
                continue  # noch offene Kerze: ihr Schlusskurs ist noch nicht bekannt
            out.append(Candle(ts, float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])))
        return out


class SyntheticSource:
    """Reproduzierbare Zufallskurse mit Bullen-, Crash- und Seitwaertsphasen.

    Nur fuer Tests und zum Durchspielen der Pruefkette ohne Netzzugang.
    Ergebnisse auf diesen Daten sagen nichts ueber echte Maerkte aus.
    """

    name = "synthetic"

    # (Anteil der Laufzeit, Drift pro Jahr, Volatilitaet pro Jahr)
    REGIMES = [
        (0.20, 1.20, 0.60),
        (0.10, -1.80, 0.95),
        (0.20, 0.00, 0.40),
        (0.20, 0.90, 0.55),
        (0.10, -1.00, 0.80),
        (0.20, 0.30, 0.45),
    ]

    def __init__(self, *, start: int, end: int, seed: int = 7, max_limit: int = 1000,
                 start_prices: dict[str, float] | None = None, drop: dict[str, set[int]] | None = None) -> None:
        self.start = start
        self.end = end
        self.seed = seed
        self.max_limit = max_limit
        self.start_prices = start_prices or {"BTC": 30_000.0, "ETH": 2_000.0, "XRP": 0.5, "USDC": 0.92}
        self.drop = drop or {}
        self.calls = 0
        self._cache: dict[tuple[str, str], list[Candle]] = {}

    def _series(self, market: str, timeframe: str) -> list[Candle]:
        key = (market, timeframe)
        if key in self._cache:
            return self._cache[key]
        step = timeframe_ms(timeframe)
        base = market.split("/")[0]
        rng = random.Random(zlib.crc32(f"{self.seed}:{market}".encode()))
        first = (self.start // step) * step
        if first < self.start:
            first += step
        n = max(0, (self.end - first) // step)
        dt = step / (365.25 * 86_400_000)
        stable = base in {"USDC", "USDT", "EUR"}
        price = self.start_prices.get(base, 100.0)
        candles: list[Candle] = []
        bounds, acc = [], 0.0
        for share, mu, sigma in self.REGIMES:
            acc += share
            bounds.append((acc, mu, sigma))
        dropped = self.drop.get(market, set())
        for i in range(n):
            pos = i / max(n, 1)
            mu, sigma = next(((m, s) for b, m, s in bounds if pos < b), bounds[-1][1:])
            if stable:
                mu, sigma = 0.0, 0.07
            ret = (mu - 0.5 * sigma * sigma) * dt + sigma * math.sqrt(dt) * rng.gauss(0, 1)
            open_ = price
            close = open_ * math.exp(ret)
            wick = abs(sigma * math.sqrt(dt) * rng.gauss(0, 1)) * 0.5
            high = max(open_, close) * (1 + wick)
            low = min(open_, close) * (1 - wick)
            volume = abs(rng.gauss(100, 30)) + 1
            ts = first + i * step
            if ts not in dropped:
                candles.append(Candle(ts, open_, high, low, close, volume))
            price = close
        self._cache[key] = candles
        return candles

    def fetch_candles(self, market: str, timeframe: str, since: int, limit: int) -> list[Candle]:
        self.calls += 1
        limit = min(limit, self.max_limit)
        series = self._series(market, timeframe)
        return [c for c in series if c.ts >= since][:limit]
