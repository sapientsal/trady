from __future__ import annotations

from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy, register
from trady.core.strategies.indicators import RollingExtreme


@register
class Breakout(Strategy):
    name = "breakout"
    area = "swing"
    idea = (
        "Kauf, wenn der Schlusskurs das Hoch der letzten N Kerzen durchbricht. "
        "Ausstieg, wenn er unter das Tief der letzten M Kerzen faellt."
    )
    why = (
        "Ein neues Hoch zeigt, dass Kaeufer bereit sind, mehr zu zahlen als in den Wochen davor. "
        "Solche Ausbrueche setzen sich bei Krypto oft fort. Der Ausstieg am kuerzeren Tief begrenzt Verluste."
    )
    default_params = {"entry_lookback": 20, "exit_lookback": 10}
    counterparty = (
        "Wer am alten Hoch verkauft, weil der Kurs dort schon mehrmals gedreht hat, und wer gegen den Ausbruch "
        "wettet. Sie verlieren, wenn neue Kaeufer den Kurs ueber die alte Grenze tragen."
    )
    stop_loss = 0.10

    def __init__(self, markets: list[str], **params) -> None:
        super().__init__(markets, **params)
        self._entry = {m: RollingExtreme(self.params["entry_lookback"]) for m in self.markets}
        self._exit = {m: RollingExtreme(self.params["exit_lookback"]) for m in self.markets}
        self._long = {m: False for m in self.markets}
        self._reason = {m: "kein Ausbruch" for m in self.markets}

    @property
    def warmup(self) -> int:
        return max(self.params["entry_lookback"], self.params["exit_lookback"])

    def on_bar(self, ts: int, bars: dict[str, Candle]) -> list[Signal]:
        signals = []
        share = 1.0 / len(self.markets)
        for market in self.markets:
            bar = bars.get(market)
            if bar is None:
                continue
            # Vergleich mit dem Kanal der VORHERIGEN Kerzen, erst danach wird die aktuelle aufgenommen
            entry, exit_ = self._entry[market], self._exit[market]
            if not self._long[market] and entry.ready and bar.close > entry.high:
                self._long[market] = True
                self._reason[market] = f"Schluss ueber {self.params['entry_lookback']}-Kerzen-Hoch"
            elif self._long[market] and exit_.ready and bar.close < exit_.low:
                self._long[market] = False
                self._reason[market] = f"Schluss unter {self.params['exit_lookback']}-Kerzen-Tief"
            signals.append(self.signal(market, share if self._long[market] else 0.0, self._reason[market], bar.close))
            entry.update(bar.high, bar.low)
            exit_.update(bar.high, bar.low)
        return signals
