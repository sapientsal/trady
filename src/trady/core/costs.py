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

    def double_spread(self) -> "CostModel":
        """Nur der Spread verdoppelt, Gebuehren und Slippage bleiben. Wird bei jedem Ergebnis zusaetzlich ausgewiesen,
        solange der Spread geschaetzt und nicht gemessen ist."""
        return replace(self, half_spread=self.half_spread * 2)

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

    def __init__(self, candles: Sequence[Candle], timeframe: str, *, exchange: str = "", market: str = "",
                 fee: Decimal | str | int = 0) -> None:
        if not candles:
            raise ValueError("FxSeries braucht Kerzen")
        # Gebuehr fuer den Tausch Euro <-> Quote-Waehrung, je Richtung (Bitvavo USDC/EUR: 0,10 %). Das Startkapital
        # wird damit getauscht, und der Euro-Ausweis zeigt, was nach dem Ruecktausch uebrig waere.
        self.fee = dec(fee)
        if not ZERO <= self.fee < ONE:
            raise ValueError("Tauschgebuehr muss zwischen 0 und 1 liegen")
        # Herkunft merken: ein Backtest-Lauf legt auch den Wechselkurs als Datensatz ab (Reproduzierbarkeit)
        self.candles, self.timeframe, self.exchange, self.market = list(candles), timeframe, exchange, market
        step = timeframe_ms(timeframe)
        self._times = [c.ts + step for c in candles]
        self._rates = [dec(c.close) for c in candles]
        self._first, self._first_ts = dec(candles[0].open), candles[0].ts
        # Ein Kurs darf nicht beliebig alt sein: laenger als ein Tag (bei Tageskerzen drei) ohne neuen Kurs heisst,
        # dass die Kursreihe den Zeitraum nicht deckt. Dann gibt es keinen Euro-Ausweis statt eines falschen.
        self.max_age_ms = max(3 * step, 86_400_000)

    def rate_at(self, ts: int) -> Decimal:
        """Letzter bis ``ts`` bekannter Kurs. Wirft, wenn es fuer ``ts`` keinen (aktuellen) Kurs gibt."""
        idx = bisect_right(self._times, ts)
        if not idx:
            if ts < self._first_ts:
                raise ValueError(f"Kein Euro-Kurs {self.market or ''} vor Beginn der Kursreihe: ein spaeterer Kurs "
                                 "waere ein Blick in die Zukunft")
            return self._first
        if ts - self._times[idx - 1] > self.max_age_ms:
            raise ValueError(f"Euro-Kurs {self.market or ''} ist veraltet: letzter Kurs liegt "
                             f"{(ts - self._times[idx - 1]) // 3_600_000} Stunden zurueck")
        return self._rates[idx - 1]

    def without_fee(self) -> "FxSeries":
        """Dieselbe Kursreihe ohne Tauschgebuehr (fuer Abschnitte, zwischen denen nicht getauscht wird)."""
        return FxSeries(self.candles, self.timeframe, exchange=self.exchange, market=self.market)

    def require_coverage(self, start: int, end: int) -> None:
        """Wirft, wenn die Kursreihe den Zeitraum ``start`` bis ``end`` nicht deckt."""
        self.rate_at(start)
        self.rate_at(end)
        gaps = [b - a for a, b in zip(self._times, self._times[1:]) if b > start and a < end]
        if gaps and max(gaps) > self.max_age_ms:
            raise ValueError(f"Euro-Kurs {self.market or ''} hat im Zeitraum eine Luecke von {max(gaps) // 3_600_000} Stunden")


class ConstantFx:
    """Quote-Waehrung ist Euro (oder Test)."""

    fee = ZERO                 # Quote-Waehrung ist Euro: kein Tausch, keine Tauschgebuehr

    def __init__(self, rate: Decimal | int | str = 1) -> None:
        self.rate = dec(rate)

    def rate_at(self, ts: int) -> Decimal:
        return self.rate

    def without_fee(self) -> "ConstantFx":
        return self
