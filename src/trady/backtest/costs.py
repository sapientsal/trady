"""Kostenmodell: Gebuehren, Slippage, Spread. Dazu der Euro-Kurs der Quote-Waehrung."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from typing import Sequence

from trady.config import Config
from trady.models import Candle, timeframe_ms


@dataclass(frozen=True)
class CostModel:
    maker_fee: float
    taker_fee: float
    slippage: float          # je Market-Order, Anteil vom Preis
    half_spread: float       # halber Spread, Anteil vom Preis
    limit_through: float = 0.0002   # so weit muss der Kurs DURCH das Limit handeln

    def __post_init__(self) -> None:
        if min(self.maker_fee, self.taker_fee, self.slippage, self.half_spread, self.limit_through) < 0:
            raise ValueError("Kosten duerfen nicht negativ sein")

    def stressed(self, factor: float = 2.0) -> "CostModel":
        """Haertetest: doppelte Gebuehren und doppelte Slippage (Bauplan 4)."""
        return replace(
            self,
            maker_fee=self.maker_fee * factor,
            taker_fee=self.taker_fee * factor,
            slippage=self.slippage * factor,
            half_spread=self.half_spread * factor,
        )

    @classmethod
    def free(cls) -> "CostModel":
        return cls(0.0, 0.0, 0.0, 0.0, 0.0)

    @classmethod
    def from_config(cls, cfg: Config, quote: str) -> "CostModel":
        fees = cfg.get(f"fees.{quote}")
        if not fees:
            raise KeyError(f"Keine Gebuehren fuer Quote-Waehrung {quote!r} konfiguriert")
        return cls(
            maker_fee=fees["maker"],
            taker_fee=fees["taker"],
            slippage=cfg.get("costs.slippage", 0.0),
            half_spread=cfg.get("costs.half_spread", 0.0),
            limit_through=cfg.get("costs.limit_through", 0.0),
        )


class FxSeries:
    """Wert einer Einheit Quote-Waehrung in Euro, je Zeitpunkt.

    Ein Kurs gilt erst ab dem Schluss seiner Kerze als bekannt.
    """

    def __init__(self, candles: Sequence[Candle], timeframe: str) -> None:
        if not candles:
            raise ValueError("FxSeries braucht Kerzen")
        step = timeframe_ms(timeframe)
        self._times = [c.ts + step for c in candles]
        self._rates = [c.close for c in candles]
        self._first = candles[0].open

    def rate_at(self, ts: int) -> float:
        """Letzter bis ``ts`` bekannter Kurs."""
        idx = bisect_right(self._times, ts)
        return self._rates[idx - 1] if idx else self._first


class ConstantFx:
    """Quote-Waehrung ist Euro (oder Test)."""

    def __init__(self, rate: float = 1.0) -> None:
        self.rate = rate

    def rate_at(self, ts: int) -> float:
        return self.rate
