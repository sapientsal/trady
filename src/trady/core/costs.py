"""Kostenmodell: Gebuehren, Slippage, Spread. Dazu der Euro-Kurs der Quote-Waehrung."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, fields, replace
from decimal import Decimal
from typing import Sequence

from trady.core.config import Config
from trady.core.models import Candle, timeframe_ms
from trady.core.money import ONE, ZERO, dec


@dataclass(frozen=True)
class CostModel:
    maker_fee: Decimal
    taker_fee: Decimal
    slippage: Decimal          # je Market-Order, Anteil vom Preis
    half_spread: Decimal       # halber Spread, Anteil vom Preis
    limit_through: Decimal = Decimal("0.0002")   # so weit muss der Kurs DURCH das Limit handeln

    def __post_init__(self) -> None:
        for f in fields(self):
            object.__setattr__(self, f.name, dec(getattr(self, f.name)))
        if min(self.maker_fee, self.taker_fee, self.slippage, self.half_spread, self.limit_through) < 0:
            raise ValueError("Kosten duerfen nicht negativ sein")

    def stressed(self, factor: int | Decimal = 2) -> "CostModel":
        """Haertetest: doppelte Gebuehren und doppelte Slippage (Bauplan 4)."""
        factor = dec(factor)
        return replace(
            self,
            maker_fee=self.maker_fee * factor,
            taker_fee=self.taker_fee * factor,
            slippage=self.slippage * factor,
            half_spread=self.half_spread * factor,
        )

    @classmethod
    def free(cls) -> "CostModel":
        return cls(ZERO, ZERO, ZERO, ZERO, ZERO)

    @classmethod
    def from_config(cls, cfg: Config, quote: str) -> "CostModel":
        fees = cfg.get(f"fees.{quote}")
        if not fees:
            raise KeyError(f"Keine Gebuehren fuer Quote-Waehrung {quote!r} konfiguriert")
        missing = [k for k in ("costs.slippage", "costs.half_spread", "costs.limit_through") if cfg.get(k) is None]
        if missing or "maker" not in fees or "taker" not in fees:
            raise KeyError(f"Kostenmodell unvollstaendig: {missing or 'Gebuehren'}")       # kein stiller Wert 0
        return cls(
            maker_fee=fees["maker"],
            taker_fee=fees["taker"],
            slippage=cfg.require("costs.slippage"),
            half_spread=cfg.require("costs.half_spread"),
            limit_through=cfg.require("costs.limit_through"),
        )


# --- Ausfuehrungsregeln -------------------------------------------------------
# Backtest und Paper Trading nutzen genau diese Funktionen. So gelten in beiden
# dieselben Kosten- und Slippage-Annahmen (Bauplan 6).

def market_fill_price(ref_price: Decimal, buy: bool, costs: CostModel) -> Decimal:
    """Preis einer Market-Order: Referenzpreis plus/minus halber Spread und Slippage."""
    adj = costs.half_spread + costs.slippage
    return ref_price * (ONE + adj) if buy else ref_price * (ONE - adj)


def limit_is_filled(limit: Decimal, bar: Candle, buy: bool, costs: CostModel) -> bool:
    """Eine Limit-Order gilt nur als gefuellt, wenn der Kurs klar DURCH das Limit gehandelt hat."""
    if buy:
        return bar.low < limit * (1 - costs.limit_through)
    return bar.high > limit * (1 + costs.limit_through)


def stop_fill_price(stop: Decimal, bar: Candle, costs: CostModel) -> Decimal | None:
    """Preis, zu dem ein Stop-Loss (Verkauf) auf dieser Kerze ausgeloest wird, oder None.

    Eroeffnet die Kerze schon unter dem Stop, wird zur (schlechteren) Eroeffnung verkauft.
    """
    if bar.low > stop:
        return None
    return market_fill_price(min(stop, bar.open), False, costs)


class FxSeries:
    """Wert einer Einheit Quote-Waehrung in Euro, je Zeitpunkt.

    Ein Kurs gilt erst ab dem Schluss seiner Kerze als bekannt.
    """

    def __init__(self, candles: Sequence[Candle], timeframe: str, *, exchange: str = "", market: str = "") -> None:
        if not candles:
            raise ValueError("FxSeries braucht Kerzen")
        # Herkunft merken: ein Backtest-Lauf legt auch den Wechselkurs als Datensatz ab (Reproduzierbarkeit)
        self.candles, self.timeframe, self.exchange, self.market = list(candles), timeframe, exchange, market
        step = timeframe_ms(timeframe)
        self._times = [c.ts + step for c in candles]
        self._rates = [dec(c.close) for c in candles]
        self._first = dec(candles[0].open)

    def rate_at(self, ts: int) -> Decimal:
        """Letzter bis ``ts`` bekannter Kurs."""
        idx = bisect_right(self._times, ts)
        return self._rates[idx - 1] if idx else self._first


class ConstantFx:
    """Quote-Waehrung ist Euro (oder Test)."""

    def __init__(self, rate: Decimal | int | str = 1) -> None:
        self.rate = dec(rate)

    def rate_at(self, ts: int) -> Decimal:
        return self.rate
