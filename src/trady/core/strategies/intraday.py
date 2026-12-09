"""Day-Trading-Strategien (1-, 5- und 15-Minuten-Kerzen).

Gemeinsame Regeln:

* Ein Tag ist der UTC-Tag. Ab 23:00 UTC wird nichts mehr gehalten: das Ziel
  jedes Marktes ist dann null, die Position wird zur naechsten Kerze verkauft.
* Stops werden am Schlusskurs der Kerze geprueft und zur naechsten Eroeffnung
  ausgefuehrt. Das ist langsamer als eine Stop-Order an der Boerse und damit
  die vorsichtigere Annahme.
* Nach einem Stop wird der Markt an diesem Tag nicht noch einmal gekauft.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo

from trady.core.models import Candle, Signal
from trady.core.strategies.base import Strategy, register
from trady.core.strategies.indicators import RollingMean, RollingStd

DAY_MS = 86_400_000
MINUTE_MS = 60_000
EOD_MINUTE = 23 * 60            # ab hier keine Position mehr
NEW_YORK = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")


class IntradayStrategy(Strategy):
    """Basis: Zustand je Markt, Tageswechsel, Zwangsausstieg vor Tagesende."""

    area = "daytrading"

    def __init__(self, markets: list[str], **params) -> None:
        super().__init__(markets, **params)
        self._day: int | None = None
        self._long = {m: False for m in self.markets}
        self._entry = {m: 0.0 for m in self.markets}
        self._blocked = {m: False for m in self.markets}     # nach Stop: heute kein neuer Kauf
        self._reason = {m: "kein Signal" for m in self.markets}

    # -- von der Strategie zu liefern ---------------------------------------

    def new_day(self) -> None:
        """Tageszustand zuruecksetzen."""

    def update(self, market: str, ts: int, bar: Candle) -> None:
        """Indikatoren mit der neuen Kerze fuettern (immer, auch nach Handelsschluss)."""

    def want_entry(self, market: str, ts: int, bar: Candle) -> str | None:
        """Grund fuer einen Einstieg oder None."""
        return None

    def want_exit(self, market: str, ts: int, bar: Candle) -> tuple[str, bool] | None:
        """(Grund, war_stop) fuer einen Ausstieg oder None."""
        return None

    # -- Ablauf -------------------------------------------------------------

    @staticmethod
    def minute_of_day(ts: int) -> int:
        return (ts % DAY_MS) // MINUTE_MS

    def enter(self, market: str, bar: Candle, reason: str) -> None:
        self._long[market], self._entry[market], self._reason[market] = True, bar.close, reason

    def leave(self, market: str, reason: str, stop: bool = False) -> None:
        self._long[market], self._reason[market] = False, reason
        if stop:
            self._blocked[market] = True

    def on_bar(self, ts: int, bars: dict[str, Candle]) -> list[Signal]:
        day = ts // DAY_MS
        if day != self._day:
            self._day = day
            self._blocked = {m: False for m in self.markets}
            self.new_day()
        closing = self.minute_of_day(ts) >= EOD_MINUTE
        share = 1.0 / len(self.markets)
        out = []
        for market in self.markets:
            bar = bars.get(market)
            if bar is None:
                continue
            self.update(market, ts, bar)
            if closing:
                if self._long[market]:
                    self.leave(market, "Tagesende: Position schliessen")
            elif self._long[market]:
                exit_ = self.want_exit(market, ts, bar)
                if exit_:
                    self.leave(market, exit_[0], exit_[1])
            elif not self._blocked[market]:
                reason = self.want_entry(market, ts, bar)
                if reason:
                    self.enter(market, bar, reason)
            out.append(self.signal(market, share if self._long[market] else 0.0, self._reason[market], bar.close))
        return out


@register
class VwapReversion(IntradayStrategy):
    name = "vwap_reversion"
    idea = "Kauf, wenn der Kurs deutlich unter dem Tages-VWAP liegt. Ausstieg bei Rueckkehr zum VWAP oder am Stop."
    why = (
        "Der VWAP ist der Durchschnittspreis des Tages, an dem sich viele Haendler orientieren. "
        "Starke Abweichungen nach unten werden an ruhigen Tagen oft wieder aufgeholt."
    )
    default_params = {"entry_dev": 0.010, "stop": 0.015, "min_bars": 12}
    counterparty = (
        "Haendler, die an einem ruhigen Tag in eine kurze Schwaeche hinein verkaufen (grosse Market-Order, "
        "ausgeloeste Stops). Sie zahlen fuer sofortige Ausfuehrung einen Preis unter dem Tagesdurchschnitt."
    )

    def __init__(self, markets: list[str], **params) -> None:
        super().__init__(markets, **params)
        self.new_day()

    @property
    def warmup(self) -> int:
        return self.params["min_bars"]

    def new_day(self) -> None:
        self._pv = {m: 0.0 for m in self.markets}
        self._vol = {m: 0.0 for m in self.markets}
        self._bars = {m: 0 for m in self.markets}

    def vwap(self, market: str) -> float | None:
        if self._vol[market] <= 0 or self._bars[market] < self.params["min_bars"]:
            return None
        return self._pv[market] / self._vol[market]

    def update(self, market: str, ts: int, bar: Candle) -> None:
        self._pv[market] += (bar.high + bar.low + bar.close) / 3 * bar.volume
        self._vol[market] += bar.volume
        self._bars[market] += 1

    def want_entry(self, market, ts, bar):
        vwap = self.vwap(market)
        if vwap and bar.close < vwap * (1 - self.params["entry_dev"]):
            return f"Kurs {1 - bar.close / vwap:.1%} unter Tages-VWAP"
        return None

    def want_exit(self, market, ts, bar):
        vwap = self.vwap(market)
        if bar.close < self._entry[market] * (1 - self.params["stop"]):
            return "Stop", True
        if vwap and bar.close >= vwap:
            return "Rueckkehr zum VWAP", False
        return None


@register
class OpeningRangeBreakout(IntradayStrategy):
    name = "opening_range_breakout"
    idea = (
        "Spanne der ersten Stunde nach US-Boersenoeffnung (9:30 New York, meist 15:30 deutscher Zeit) merken. "
        "Kauf beim Ausbruch nach oben, Stop am unteren Rand der Spanne."
    )
    why = (
        "Zur US-Eroeffnung kommt das meiste Volumen in den Markt. Die Richtung, in die der Kurs aus der "
        "ersten Stunde ausbricht, haelt oft fuer den Rest des Tages."
    )
    default_params = {"range_minutes": 60}
    counterparty = (
        "Wer in der ersten Stunde gegen die Richtung des Tages steht und am Rand der Spanne verkauft. "
        "Sie verlieren, wenn das Volumen der US-Eroeffnung den Kurs aus der Spanne traegt."
    )
    stop_loss = 0.02
    OPEN_MINUTE = 9 * 60 + 30

    def __init__(self, markets: list[str], **params) -> None:
        super().__init__(markets, **params)
        self.new_day()

    @property
    def warmup(self) -> int:
        return 1

    def new_day(self) -> None:
        self._high = {m: None for m in self.markets}
        self._low = {m: None for m in self.markets}
        self._traded = {m: False for m in self.markets}
        self._phase = {m: "vor" for m in self.markets}       # vor | spanne | danach

    @staticmethod
    def ny_minute(ts: int) -> int:
        local = datetime.fromtimestamp(ts / 1000, tz=UTC).astimezone(NEW_YORK)
        return local.hour * 60 + local.minute

    def update(self, market: str, ts: int, bar: Candle) -> None:
        minute = self.ny_minute(ts)
        start, end = self.OPEN_MINUTE, self.OPEN_MINUTE + self.params["range_minutes"]
        if start <= minute < end:
            self._phase[market] = "spanne"
            self._high[market] = bar.high if self._high[market] is None else max(self._high[market], bar.high)
            self._low[market] = bar.low if self._low[market] is None else min(self._low[market], bar.low)
        elif minute >= end and self._phase[market] == "spanne":
            self._phase[market] = "danach"

    def want_entry(self, market, ts, bar):
        if self._phase[market] != "danach" or self._traded[market]:
            return None
        if bar.close > self._high[market]:
            self._traded[market] = True
            return "Ausbruch ueber die Spanne der ersten Stunde"
        return None

    def want_exit(self, market, ts, bar):
        low = self._low[market]
        if low is not None and bar.close < low:
            return "Stop: unter die Spanne gefallen", True
        return None


@register
class IntradayMomentum(IntradayStrategy):
    name = "intraday_momentum"
    idea = (
        "Einstieg, wenn das Volumen einer Kerze ein Vielfaches des Ueblichen erreicht und sie klar im Plus schliesst. "
        "Enger Stop, Ausstieg spaetestens nach einer festen Zahl Kerzen."
    )
    why = (
        "Ein ploetzlicher Volumenanstieg mit Richtung zeigt, dass grosse Kaeufer aktiv sind. "
        "Die Bewegung laeuft oft noch einige Kerzen weiter. Der enge Stop haelt Fehlsignale billig."
    )
    default_params = {"vol_mult": 3.0, "lookback": 20, "stop": 0.006, "hold_bars": 12}
    counterparty = (
        "Wer einem grossen Kaeufer frueh Coins verkauft, bevor dessen Auftrag abgearbeitet ist "
        "(Market Maker und Gewinnmitnehmer). Sie verlieren die restliche Bewegung."
    )

    def __init__(self, markets: list[str], **params) -> None:
        super().__init__(markets, **params)
        self._avg_vol = {m: RollingMean(self.params["lookback"]) for m in self.markets}
        self._prev_avg: dict[str, float | None] = {m: None for m in self.markets}
        self._age = {m: 0 for m in self.markets}

    @property
    def warmup(self) -> int:
        return self.params["lookback"] + 1

    def update(self, market: str, ts: int, bar: Candle) -> None:
        # Vergleich mit dem Durchschnitt der VORHERIGEN Kerzen
        self._prev_avg[market] = self._avg_vol[market].value
        self._avg_vol[market].update(bar.volume)
        if self._long[market]:
            self._age[market] += 1

    def want_entry(self, market, ts, bar):
        avg = self._prev_avg[market]
        if avg is None or avg <= 0 or bar.close <= bar.open:
            return None
        strong_close = bar.high > bar.low and (bar.close - bar.low) / (bar.high - bar.low) > 0.7
        if bar.volume > self.params["vol_mult"] * avg and strong_close:
            self._age[market] = 0
            return f"Volumen {bar.volume / avg:.1f}x mit Richtung nach oben"
        return None

    def want_exit(self, market, ts, bar):
        if bar.close < self._entry[market] * (1 - self.params["stop"]):
            return "Stop", True
        if self._age[market] >= self.params["hold_bars"]:
            return f"Zeit-Ausstieg nach {self.params['hold_bars']} Kerzen", False
        return None


@register
class VolatilitySqueeze(IntradayStrategy):
    name = "volatility_squeeze"
    idea = (
        "Sind die Bollinger-Baender viel enger als ueblich, steht oft eine groessere Bewegung an. "
        "Kauf beim Ausbruch ueber das obere Band, Ausstieg beim Rueckfall unter die Mitte."
    )
    why = (
        "Schwankung kommt in Wellen: Auf sehr ruhige Phasen folgen heftige. "
        "Wer den Ausbruch aus der Ruhe kauft, ist frueh in der neuen Bewegung."
    )
    default_params = {"window": 20, "squeeze_lookback": 96, "squeeze_ratio": 0.5}
    counterparty = (
        "Wer in der ruhigen Phase auf weiter enge Kurse setzt und am oberen Band verkauft. "
        "Sie verlieren, wenn die Schwankung zurueckkommt und der Kurs in Ausbruchsrichtung weiterlaeuft."
    )
    stop_loss = 0.015
    BAND = 2.0      # uebliche Bollinger-Breite, bewusst keine Stellschraube

    def __init__(self, markets: list[str], **params) -> None:
        super().__init__(markets, **params)
        self._stats = {m: RollingStd(self.params["window"]) for m in self.markets}
        self._widths = {m: deque(maxlen=self.params["squeeze_lookback"]) for m in self.markets}
        self._armed = {m: 0 for m in self.markets}           # Kerzen, die der Squeeze noch gilt
        self._band: dict[str, tuple[float, float] | None] = {m: None for m in self.markets}

    @property
    def warmup(self) -> int:
        return self.params["window"] + self.params["squeeze_lookback"]

    def update(self, market: str, ts: int, bar: Candle) -> None:
        stats, widths = self._stats[market], self._widths[market]
        # Baender aus den VORHERIGEN Kerzen: der Ausbruch wird an ihnen gemessen
        if stats.ready and stats.mean:
            mean, std = stats.mean, stats.std
            width = std / mean
            # eng = Bandbreite unter einem Bruchteil des Medians der letzten Kerzen
            if len(widths) == widths.maxlen and width < self.params["squeeze_ratio"] * sorted(widths)[len(widths) // 2]:
                self._armed[market] = self.params["window"]
            elif self._armed[market] > 0:
                self._armed[market] -= 1
            widths.append(width)
            self._band[market] = (mean, mean + self.BAND * std)
        stats.update(bar.close)

    def want_entry(self, market, ts, bar):
        band = self._band[market]
        if band and self._armed[market] > 0 and bar.close > band[1]:
            self._armed[market] = 0
            return "Ausbruch nach enger Phase"
        return None

    def want_exit(self, market, ts, bar):
        band = self._band[market]
        if band and bar.close < band[0]:
            return "Rueckfall unter die Mitte der Baender", bar.close < self._entry[market]
        return None
