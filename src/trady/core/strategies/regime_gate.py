"""Marktphasen-Filter (Betriebssicherung 4): schaltet eine Strategie je nach Phase an oder aus."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from trady.core.regimes import BEAR, BULL, CHAOS, SIDEWAYS, UNKNOWN, RegimeClassifier
from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy

#: Welche Strategie in welcher Phase handeln darf. In der Phase "Chaos" handelt nichts.
DEFAULT_PHASES: dict[str, tuple[str, ...]] = {
    "sma_trend": (BULL, SIDEWAYS, BEAR),
    "breakout": (BULL, SIDEWAYS),
    "momentum_rotation": (BULL, SIDEWAYS),
    "rsi_reversion": (SIDEWAYS, BULL),
    "vwap_reversion": (SIDEWAYS,),
    "opening_range_breakout": (BULL, BEAR, SIDEWAYS),
    "intraday_momentum": (BULL, SIDEWAYS),
    "volatility_squeeze": (BULL, SIDEWAYS),
}


class RegimeGate(Strategy):
    """Huellt eine Strategie ein. Ausserhalb der erlaubten Phasen ist ihr Ziel Cash.

    Die Phase wird am ersten Markt der Strategie bestimmt und nutzt nur
    geschlossene Kerzen. Der Filter zaehlt als eigene Variante und muss
    dieselbe Pruefung bestehen wie jede Strategie.
    """

    idea = "Zusatz: Strategie handelt nur in den Marktphasen, zu denen sie passt. Im Chaos handelt nichts."
    why = "Trendfolge verliert im Seitwaertsmarkt, Mean Reversion im Crash. Wer die falsche Phase auslaesst, spart Verluste."
    default_params = {"regime_days": 30}

    def __init__(self, inner: Strategy, allowed: tuple[str, ...] | None = None, timeframe: str = "1d", **params: Any) -> None:
        super().__init__(inner.markets, **params)
        self.inner = inner
        base = inner.name.split("+")[0]
        self.allowed = tuple(allowed) if allowed is not None else DEFAULT_PHASES.get(base, (BULL, SIDEWAYS))
        if CHAOS in self.allowed:
            raise ValueError("In der Phase Chaos wird nicht gehandelt")
        self.name = f"{inner.name}+phasenfilter"
        self.area = inner.area
        self.order_type = inner.order_type
        self._clf = RegimeClassifier.for_timeframe(timeframe, days=self.params["regime_days"])
        self.phase = UNKNOWN

    def stop_distance(self):
        return self.inner.stop_distance()

    @property
    def warmup(self) -> int:
        return max(self.inner.warmup, self._clf.lookback + 1)

    @property
    def variant_key(self) -> str:
        return f"{self.inner.variant_key}+phasenfilter{sorted(self.params.items())}{sorted(self.allowed)}"

    def on_bar(self, ts: int, bars: dict[str, Candle]) -> list[Signal]:
        reference = bars.get(self.markets[0])
        if reference is not None:
            self.phase = self._clf.update(reference.close)
        signals = self.inner.handle_bar(ts, bars)
        if self.phase in self.allowed:
            return signals
        return [replace(s, target_weight=0.0, reason=f"Phasenfilter: Phase '{self.phase}' nicht erlaubt")
                if s.target_weight > 0 else s for s in signals]
