"""Dauerbetrieb: holt neue Kerzen, treibt die Handels-Engine, gleicht ab, meldet sich.

Reihenfolge beim Start (Robustheit 2): erst Historie laden und Strategien
aufwaermen, dann mit dem Boersenkonto abgleichen, erst danach handeln.
"""

from __future__ import annotations

import time
from typing import Callable, Protocol

from trady.data.sources import CandleSource
from trady.data.store import CandleStore
from trady.db import audit
from trady.models import Candle, iso, timeframe_ms
from trady.ops import heartbeat
from trady.ops.notify import Notifier
from trady.trading.engine import TradingEngine


class PriceSource(Protocol):
    def fetch_prices(self, markets: list[str]) -> dict[str, float]:
        """Aktueller Kurs je Markt."""
        ...


class CcxtPrices:
    def __init__(self, client) -> None:
        self._client = client

    def fetch_prices(self, markets: list[str]) -> dict[str, float]:
        tickers = self._client.fetch_tickers(markets)
        return {m: float(t["last"]) for m, t in tickers.items() if t.get("last")}


class LastClosePrices:
    """Kurs = letzter gespeicherter Schlusskurs. Fuer Testdaten und als Notbehelf ohne Ticker."""

    def __init__(self, store: CandleStore, exchange: str) -> None:
        self._conn, self._exchange = store.conn, exchange

    def fetch_prices(self, markets: list[str]) -> dict[str, float]:
        out = {}
        for market in markets:
            row = self._conn.execute("SELECT close FROM candles WHERE exchange = ? AND market = ? ORDER BY ts DESC LIMIT 1",
                                     (self._exchange, market)).fetchone()
            if row:
                out[market] = float(row[0])
        return out


def status_text(engine: TradingEngine, clock: Callable[[], float] = time.time) -> str:
    e = engine
    now = int(clock() * 1000)
    risk = e.risk.status(now)
    lines = [f"Modus {e.mode}, Kapital {e.total_equity():.2f} (Start {e.initial_capital():.2f})",
             f"Offene Positionen: {len(e._positions())}"]
    if risk["killed"]:
        lines.append(f"NOTABSCHALTUNG aktiv: {risk['kill_reason']}")
    if risk["day_stops"]:
        lines.append(f"Tages-Stopp in: {', '.join(risk['day_stops'])}")
    if e.halted:
        lines.append("ANGEHALTEN: Abgleich mit dem Boersenkonto weicht ab")
    age = heartbeat.age_seconds(e.conn, clock=clock)
    lines.append(f"Letztes Lebenszeichen: {'nie' if age is None else f'vor {age:.0f} s'} ({iso(now)} UTC)")
    return "\n".join(lines)


class LiveRunner:
    def __init__(self, engine: TradingEngine, source: CandleSource, prices: PriceSource, store: CandleStore,
                 notifier: Notifier, *, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, reconcile_every: float = 60.0,
                 ping: Callable[[], None] | None = None, warmup_extra: int = 50,
                 daily: Callable[[], None] | None = None,
                 background: list[Callable[[], object]] | None = None) -> None:
        self.engine, self.source, self.prices, self.store, self.notifier = engine, source, prices, store, notifier
        self._clock, self._sleep, self._ping = clock, sleep, ping
        self.reconcile_every = reconcile_every
        self.warmup_extra = warmup_extra
        self._last_reconcile = 0.0
        self._daily = daily
        self.background = background or []     # Nebenaufgaben (Agenten, Lernkreislauf): duerfen den Handel nie stoeren
        self._day: int | None = None
        self._source_down = False
        self.started = False

    def _timeframes(self) -> dict[str, list[str]]:
        out: dict[str, set[str]] = {}
        for slot in self.engine.slots.values():
            out.setdefault(slot.timeframe, set()).update(slot.strategy.markets)
        return {tf: sorted(markets) for tf, markets in out.items()}

    def _now_ms(self) -> int:
        return int(self._clock() * 1000)

    # -- Start --------------------------------------------------------------

    def start(self) -> None:
        """Aufwaermen, abgleichen, dann erst handeln."""
        for timeframe, markets in self._timeframes().items():
            step = timeframe_ms(timeframe)
            need = max(s.strategy.warmup for s in self.engine._slots(timeframe)) + self.warmup_extra
            end = (self._now_ms() // step) * step
            history: dict[str, list[Candle]] = {}
            for market in markets:
                start = end - need * step
                cursor = start
                while cursor < end:
                    batch = self.source.fetch_candles(market, timeframe, cursor, self.source.max_limit)
                    batch = [c for c in batch if cursor <= c.ts < end]
                    if not batch:
                        break
                    self.store.upsert(self.source.name, market, timeframe, batch)
                    cursor = batch[-1].ts + step
                history[market] = self.store.load(self.source.name, market, timeframe, start, end)
            # Kerzen, die die Engine schon verarbeitet hat, dienen nur dem Aufwaermen
            done = self.engine._last_processed(timeframe)
            first = done + step if done >= 0 else end
            self.engine.warm_up(timeframe, {m: [c for c in cs if c.ts < first] for m, cs in history.items()})
        diffs = self.engine.reconcile()
        self._last_reconcile = self._clock()
        self.started = True
        state = "ANGEHALTEN wegen Abweichung im Abgleich" if diffs else "bereit"
        self.notifier.send("info", f"Bot gestartet ({self.engine.mode}), {len(self.engine.slots)} Strategien, {state}.")

    # -- ein Durchlauf ------------------------------------------------------

    def tick(self) -> int:
        """Ein Durchlauf. Liefert die Zahl der neu verarbeiteten Kerzen."""
        if not self.started:
            raise RuntimeError("Erst start() aufrufen: Aufwaermen und Abgleich kommen vor dem Handeln")
        self._commands()
        self._enforce_kill()
        processed = 0
        for timeframe, markets in self._timeframes().items():
            processed += self._process(timeframe, markets)
        if self._clock() - self._last_reconcile >= self.reconcile_every:
            self.engine.reconcile()
            self._last_reconcile = self._clock()
        day = self._now_ms() // 86_400_000
        if self._day is None:
            self._day = day
        elif day != self._day and self._daily:
            self._day = day
            self._daily()               # z. B. Abgleich Paper gegen Backtest
        for job in self.background:
            try:
                job()
            except Exception as exc:
                audit(self.engine.conn, "background_error", {"error": repr(exc)})
        heartbeat.beat(self.engine.conn, clock=self._clock, ping=self._ping)
        return processed

    def _enforce_kill(self) -> None:
        """Notabschaltung (Knopf, Telegram, Risk Manager) wird im naechsten Durchlauf umgesetzt, nicht erst zur naechsten Kerze."""
        if not self.engine.risk.killed or not self.engine._positions():
            return
        markets = sorted({p["market"] for p in self.engine._positions()})
        try:
            prices = self.prices.fetch_prices(markets)
        except Exception as exc:
            self.notifier.send("fehler", f"Notabschaltung: Kurse nicht abrufbar ({exc}). Der Stop an der Boerse schuetzt die Positionen.")
            return
        sold = self.engine.flatten(prices, self._now_ms())
        self.notifier.send("stopp", f"Notabschaltung umgesetzt: {sold} Positionen geschlossen.")

    def _process(self, timeframe: str, markets: list[str]) -> int:
        step = timeframe_ms(timeframe)
        now = self._now_ms()
        since = self.engine._last_processed(timeframe) + step
        by_ts: dict[int, dict[str, Candle]] = {}
        try:
            for market in markets:
                for c in self.source.fetch_candles(market, timeframe, since, self.source.max_limit):
                    if c.ts >= since and c.ts + step <= now:        # nur abgeschlossene Kerzen
                        by_ts.setdefault(c.ts, {})[market] = c
                        self.store.upsert(self.source.name, market, timeframe, [c])
            fresh = self.prices.fetch_prices(markets) if by_ts else {}
        except Exception as exc:        # Datenquelle weg: nicht handeln, einmal melden, weiter versuchen
            self.engine.data_ok = False
            audit(self.engine.conn, "source_error", {"timeframe": timeframe, "error": str(exc)})
            if not self._source_down:
                self._source_down = True
                self.notifier.send("fehler", f"Datenquelle nicht erreichbar ({timeframe}): {exc}")
            return 0
        self.engine.data_ok = True
        if self._source_down:
            self._source_down = False
            self.notifier.send("info", "Datenquelle wieder erreichbar.")
        timeline = sorted(by_ts)
        for i, ts in enumerate(timeline):
            self.engine.on_close(timeframe, ts, by_ts[ts], now=now if i == len(timeline) - 1 else max(now, ts + step))
            # Naechster Kurs: beim Nachholen die Eroeffnung der Folgekerze, sonst der aktuelle Kurs der Boerse
            if i + 1 < len(timeline):
                opens = {m: c.open for m, c in by_ts[timeline[i + 1]].items()}
                self.engine.on_open(timeframe, timeline[i + 1], opens)
            else:
                self.engine.on_open(timeframe, ts + step, fresh)
        return len(timeline)

    def _commands(self) -> None:
        for command in self.notifier.poll_commands():
            if command == "/stop":
                self.engine.kill("Telegram-Befehl /stop", actor="admin (telegram)")
                self.notifier.send("stopp", "Notabschaltung ausgefuehrt: alle Positionen geschlossen, Bot gestoppt.")
            elif command == "/status":
                self.notifier.send("info", self.status_text())
            else:
                self.notifier.send("info", f"Unbekannter Befehl {command}. Moeglich: /stop, /status")

    def status_text(self) -> str:
        return status_text(self.engine, self._clock)

    def run_forever(self, interval: float = 15.0) -> None:
        self.start()
        while True:
            try:
                self.tick()
            except Exception as exc:    # nichts wird still verschluckt, aber die Schleife laeuft weiter
                audit(self.engine.conn, "runner_error", {"error": repr(exc)})
                self.notifier.send("fehler", f"Fehler im Durchlauf: {exc!r}")
            self._sleep(interval)
