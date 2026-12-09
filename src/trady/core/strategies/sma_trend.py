from __future__ import annotations

from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy, register
from trady.core.strategies.indicators import RollingMean


@register
class SmaTrend(Strategy):
    name = "sma_trend"
    area = "swing"
    idea = (
        "Trendfolge mit zwei gleitenden Durchschnitten. Liegt der schnelle ueber dem langsamen, "
        "ist der Markt im Aufwaertstrend: investiert. Sonst Cash."
    )
    why = (
        "Krypto laeuft in langen Trends und tiefen Crashs. Wer in Abwaertstrends in Cash ist, "
        "vermeidet die groessten Verluste, auch wenn er Wendepunkte spaet erwischt."
    )
    default_params = {"fast": 50, "slow": 200}
    counterparty = (
        "Wer in langen Abwaertstrends haelt oder nachkauft und wer nach einer Wende zu frueh verkauft: "
        "Anleger, die auf eine schnelle Rueckkehr zum alten Kurs setzen. Sie verlieren, weil Trends bei Krypto "
        "laenger laufen, als es der letzte Kurs nahelegt."
    )
    stop_loss = 0.15

    def __init__(self, markets: list[str], **params) -> None:
        super().__init__(markets, **params)
        if self.params["fast"] >= self.params["slow"]:
            raise ValueError("fast muss kleiner als slow sein")
        self._fast = {m: RollingMean(self.params["fast"]) for m in self.markets}
        self._slow = {m: RollingMean(self.params["slow"]) for m in self.markets}

    @property
    def warmup(self) -> int:
        return self.params["slow"]

    def on_bar(self, ts: int, bars: dict[str, Candle]) -> list[Signal]:
        signals = []
        share = 1.0 / len(self.markets)
        for market in self.markets:
            bar = bars.get(market)
            if bar is None:
                continue
            fast = self._fast[market].update(bar.close)
            slow = self._slow[market].update(bar.close)
            if fast is None or slow is None:
                continue
            want_long = fast > slow
            reason = f"SMA{self.params['fast']} {'ueber' if want_long else 'unter'} SMA{self.params['slow']}"
            signals.append(self.signal(market, share if want_long else 0.0, reason, bar.close, fast=fast, slow=slow))
        return signals
