"""Volatilitaetsfilter: Zusatz fuer jede Strategie, kein eigenes Plugin."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy
from trady.core.strategies.indicators import Atr


class VolatilityFilter(Strategy):
    """Huellt eine Strategie ein und nimmt Risiko raus, wenn der Markt extrem schwankt.

    Liegt die Schwankung (ATR relativ zum Kurs) ueber ``max_atr``, wird das
    Zielgewicht des Marktes auf null gesetzt. Zwischen ``reduce_atr`` und
    ``max_atr`` wird es halbiert.
    """

    area = "swing"
    idea = "Zusatz fuer alle Strategien: bei extremer Schwankung kleiner oder gar nicht investiert."
    why = "Die groessten Verluste fallen in Phasen extremer Schwankung. Wer dann kleiner ist, verliert weniger."
    default_params = {"atr_period": 14, "reduce_atr": 0.06, "max_atr": 0.10}

    def __init__(self, inner: Strategy, **params: Any) -> None:
        super().__init__(inner.markets, **params)
        if self.params["reduce_atr"] > self.params["max_atr"]:
            raise ValueError("reduce_atr darf nicht ueber max_atr liegen")
        self.inner = inner
        self.name = f"{inner.name}+volfilter"   # eigener Name: zaehlt als eigene Variante
        self.area = inner.area
        self.order_type = inner.order_type
        self._atr = {m: Atr(self.params["atr_period"]) for m in self.markets}

    def stop_distance(self):
        return self.inner.stop_distance()

    @property
    def warmup(self) -> int:
        return max(self.inner.warmup, self.params["atr_period"])

    @property
    def variant_key(self) -> str:
        return f"{self.inner.variant_key}+volfilter{sorted(self.params.items())}"

    def recipe(self) -> dict[str, Any]:
        return {"wrap": "volfilter", "params": dict(self.params), "inner": self.inner.recipe()}

    def on_bar(self, ts: int, bars: dict[str, Candle]) -> list[Signal]:
        for market, bar in bars.items():
            if market in self._atr:
                self._atr[market].update(bar.high, bar.low, bar.close)
        out = []
        for sig in self.inner.handle_bar(ts, bars):
            rel = self._atr[sig.market].relative
            if rel is None or sig.target_weight == 0.0:
                out.append(sig)
            elif rel > self.params["max_atr"]:
                out.append(replace(sig, target_weight=0.0, reason=f"{sig.reason}; Schwankung {rel:.1%} zu hoch: raus"))
            elif rel > self.params["reduce_atr"]:
                out.append(replace(sig, target_weight=sig.target_weight / 2,
                                   reason=f"{sig.reason}; Schwankung {rel:.1%} erhoeht: halbe Groesse"))
            else:
                out.append(sig)
        return out
