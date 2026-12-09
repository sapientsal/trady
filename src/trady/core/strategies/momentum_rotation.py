from __future__ import annotations

from collections import deque

from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy, register


@register
class MomentumRotation(Strategy):
    name = "momentum_rotation"
    area = "swing"
    idea = (
        "Haelt jeweils den Coin mit der staerksten Rendite der letzten N Kerzen. "
        "Ist selbst der staerkste im Minus, geht alles in Cash."
    )
    why = (
        "Staerke haelt bei Krypto oft ueber Wochen an (Momentum). Der Cash-Ausstieg nimmt das Risiko raus, "
        "wenn der ganze Markt faellt."
    )
    default_params = {"lookback": 30, "hold_bars": 7}
    counterparty = (
        "Wer den schwaecheren Coin haelt, weil er billig aussieht, oder den staerksten zu frueh verkauft. "
        "Sie verlieren, solange Kapital weiter in den Gewinner der letzten Wochen fliesst."
    )
    stop_loss = 0.15

    def __init__(self, markets: list[str], **params) -> None:
        super().__init__(markets, **params)
        self._closes = {m: deque(maxlen=self.params["lookback"] + 1) for m in self.markets}
        self._leader: str | None = None
        self._since = 0
        self._decided = False

    @property
    def warmup(self) -> int:
        return self.params["lookback"] + 1

    def on_bar(self, ts: int, bars: dict[str, Candle]) -> list[Signal]:
        for market, bar in bars.items():
            if market in self._closes:
                self._closes[market].append(bar.close)
        full = {m: c for m, c in self._closes.items() if len(c) == c.maxlen}
        if not full:
            return []
        self._since += 1
        # Nur alle ``hold_bars`` Kerzen neu entscheiden, sonst wechselt die Strategie staendig
        if not self._decided or self._since >= self.params["hold_bars"]:
            momentum = {m: c[-1] / c[0] - 1 for m, c in full.items()}
            best = max(momentum, key=momentum.get)
            self._leader = best if momentum[best] > 0 else None
            self._since, self._decided = 0, True
        out = []
        for market in self.markets:
            bar = bars.get(market)
            if bar is None:
                continue
            if market == self._leader:
                out.append(self.signal(market, 1.0, f"staerkster Coin ueber {self.params['lookback']} Kerzen", bar.close))
            else:
                reason = "nicht der staerkste Coin" if self._leader else "alle Coins im Minus: Cash"
                out.append(self.signal(market, 0.0, reason, bar.close))
        return out
