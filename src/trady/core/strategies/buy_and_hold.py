from __future__ import annotations

from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy, register


@register
class BuyAndHold(Strategy):
    """Die Messlatte. Kauft einmal zu gleichen Teilen und haelt. Zahlt dieselben Kosten wie alle anderen."""

    name = "buy_and_hold"
    area = "swing"
    idea = "Einmal kaufen (bei mehreren Coins zu gleichen Teilen) und halten."
    why = "Das ist die Messlatte. Eine Strategie, die das nach Kosten nicht schlaegt, ist wertlos."
    default_params = {}
    benchmark = True

    @property
    def warmup(self) -> int:
        return 0

    def on_bar(self, ts: int, bars: dict[str, Candle]) -> list[Signal]:
        share = 1.0 / len(self.markets)
        return [Signal(m, share, "Kaufen und Halten") for m in self.markets if m in bars]
