from __future__ import annotations

from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy, register
from trady.core.strategies.indicators import Rsi


@register
class RsiMeanReversion(Strategy):
    name = "rsi_reversion"
    area = "swing"
    idea = (
        "Kauf nach starkem Rueckgang: RSI faellt unter die Einstiegsschwelle. "
        "Ausstieg, sobald sich der RSI erholt hat, spaetestens nach einer festen Zahl Kerzen."
    )
    why = (
        "Nach panikartigen Abverkaeufen erholt sich der Kurs oft ein Stueck, weil Zwangsverkaeufer fertig sind. "
        "Der Zeit-Ausstieg verhindert, dass aus einem Erholungs-Trade ein Dauerverlust im Crash wird."
    )
    default_params = {"period": 14, "entry": 30, "exit": 55, "max_bars": 10}
    counterparty = (
        "Zwangsverkaeufer und Panikverkaeufer: Haendler, die nach einem Absturz verkaufen muessen (Nachschuss, "
        "Stop) oder aus Angst verkaufen. Sie geben Coins unter Wert ab, wer ihnen abkauft, bekommt die Erholung."
    )
    stop_loss = 0.06

    def __init__(self, markets: list[str], **params) -> None:
        super().__init__(markets, **params)
        if self.params["entry"] >= self.params["exit"]:
            raise ValueError("entry muss kleiner als exit sein")
        self._rsi = {m: Rsi(self.params["period"]) for m in self.markets}
        self._held = {m: 0 for m in self.markets}      # Kerzen in der Position, 0 = nicht investiert
        self._reason = {m: "kein Signal" for m in self.markets}

    @property
    def warmup(self) -> int:
        return self.params["period"] + 1

    def on_bar(self, ts: int, bars: dict[str, Candle]) -> list[Signal]:
        signals = []
        share = 1.0 / len(self.markets)
        for market in self.markets:
            bar = bars.get(market)
            if bar is None:
                continue
            rsi = self._rsi[market].update(bar.close)
            if rsi is None:
                continue
            if self._held[market]:
                self._held[market] += 1
                if rsi > self.params["exit"]:
                    self._held[market], self._reason[market] = 0, f"RSI {rsi:.0f} erholt"
                elif self._held[market] > self.params["max_bars"]:
                    self._held[market], self._reason[market] = 0, f"Zeit-Ausstieg nach {self.params['max_bars']} Kerzen"
            elif rsi < self.params["entry"]:
                self._held[market], self._reason[market] = 1, f"RSI {rsi:.0f} unter {self.params['entry']}"
            signals.append(self.signal(market, share if self._held[market] else 0.0, self._reason[market], bar.close))
        return signals
