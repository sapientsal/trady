"""Dauerbetrieb: holt neue Kerzen, treibt die Handels-Engine, gleicht ab, meldet sich.

Reihenfolge beim Start (Robustheit 2): erst Historie laden und Strategien
aufwaermen, dann mit dem Boersenkonto abgleichen, erst danach handeln.
"""

from __future__ import annotations

from decimal import Decimal

from trady.core.money import dec

import time
from typing import Callable, Protocol

from trady.intelligence.dataset import allowed_gap_bars
from trady.intelligence.quality import fill_small_gaps
from trady.intelligence.sources import CandleSource
from trady.intelligence.store import CandleStore
from trady.core.db import audit
from trady.core.models import Candle, iso, timeframe_ms
from trady.core import heartbeat
from trady.core.notify import Notifier
from trady.trading.engine import TradingEngine


class PriceSource(Protocol):
    def fetch_prices(self, markets: list[str]) -> dict[str, Decimal]:
        """Aktueller Kurs je Markt."""
        ...


class CcxtPrices:
    def __init__(self, client) -> None:
        self._client = client

    def fetch_prices(self, markets: list[str]) -> dict[str, Decimal]:
        tickers = self._client.fetch_tickers(markets)
        return {m: dec(t["last"]) for m, t in tickers.items() if t.get("last")}


class LastClosePrices:
    """Kurs = letzter gespeicherter Schlusskurs. Fuer Testdaten und als Notbehelf ohne Ticker."""

    def __init__(self, store: CandleStore, exchange: str) -> None:
        self._conn, self._exchange = store.conn, exchange

    def fetch_prices(self, markets: list[str]) -> dict[str, Decimal]:
        out = {}
        for market in markets:
            row = self._conn.execute("SELECT close FROM candles WHERE exchange = ? AND market = ? ORDER BY ts DESC LIMIT 1",
                                     (self._exchange, market)).fetchone()
            if row:
                out[market] = row[0]
        return out


def process_lock(conn, account_id: int, mode: str) -> None:
    """Je Konto und Modus darf nur ein Handelsprozess laufen. Die Sperre haengt an der Datenbankverbindung und loest
    sich von selbst, wenn der Prozess endet. Sie wird genommen, bevor irgendetwas angelegt wird (offener Punkt 4)."""
    key = 724_000_000 + account_id * 2 + (1 if mode == "live" else 0)
    if not conn.execute("SELECT pg_try_advisory_lock(?)", (key,)).fetchone()[0]:
        raise RuntimeError(f"Fuer Konto {account_id} ({mode}) laeuft bereits ein Handelsprozess. Zweiter Start abgelehnt.")
    conn.commit()


def status_text(engine: TradingEngine, clock: Callable[[], float] = time.time) -> str:
    e = engine
    now = int(clock() * 1000)
    lines = [f"Modus {e.mode}, Kapital {e.total_equity():.2f} (Start {e.initial_capital():.2f})",
             f"Offene Positionen: {len(e._positions())}"]
    if e.halted:
        lines.append(f"ANGEHALTEN: {e.halt_reason()}")
    age = heartbeat.age_seconds(e.conn, clock=clock)
    lines.append(f"Letztes Lebenszeichen: {'nie' if age is None else f'vor {age:.0f} s'} ({iso(now)} UTC)")
    return "\n".join(lines)


class LiveRunner:
    def __init__(self, engine: TradingEngine, source: CandleSource, prices: PriceSource, store: CandleStore,
                 notifier: Notifier, *, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, reconcile_every: float = 60.0,
                 ping: Callable[[], None] | None = None, warmup_extra: int = 50,
                 background: list[Callable[[], object]] | None = None, max_no_trade_hours: float = 8.0,
                 no_trade_grace: float = 60.0) -> None:
        self.engine, self.source, self.prices, self.store, self.notifier = engine, source, prices, store, notifier
        self._clock, self._sleep, self._ping = clock, sleep, ping
        self.reconcile_every = reconcile_every
        self.warmup_extra = warmup_extra
        self._last_reconcile = 0.0
        self.background = background or []     # Nebenaufgaben (Agenten, Lernkreislauf): duerfen den Handel nie stoeren
        self._source_down = False
        self._gaps: set[tuple[str, str]] = set()      # (Zeitrahmen, Markt) mit gemeldeter Datenluecke
        # Bitvavo liefert fuer ein Intervall ohne Handel keine Kerze. Bis zu dieser Dauer gilt eine fehlende Kerze als
        # "kein Handel" (flache Kerze zum letzten Schlusskurs, wie im Backtest), darueber als Datenluecke.
        self.max_no_trade_hours = max_no_trade_hours
        self.no_trade_grace = no_trade_grace           # Sekunden, die eine eben geschlossene Kerze noch unterwegs sein darf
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
        self._lock()
        for timeframe, markets in self._timeframes().items():
            step = timeframe_ms(timeframe)
            need = max(s.strategy.warmup for s in self.engine._slots(timeframe)) + self.warmup_extra
            end = (self._now_ms() // step) * step
            history: dict[str, list[Candle]] = {}
            # Kerzen, die die Engine schon verarbeitet hat, dienen nur dem Aufwaermen
            done = self.engine._last_processed(timeframe)
            first = done + step if done >= 0 else end
            # Jede Strategie wird ab demselben Punkt aufgewaermt wie bei ihrem ersten Start (P3-F11). Beim ersten Start
            # ist das ``end - need``, wie bisher und wie im taeglichen Abgleich mit dem Backtest.
            since = {s.strategy.name: self.engine.warm_anchor(s.strategy.name, end - need * step)
                     for s in self.engine._slots(timeframe)}
            start = min(since.values())
            for market in markets:
                # Was schon gespeichert ist, wird nicht neu geholt: die Strategie soll beim Neustart genau die Kerzen
                # wiedersehen, die sie vorher gesehen hat. Geholt wird nur, was seit der juengsten gespeicherten fehlt.
                span = self.store.span(self.source.name, market, timeframe) if done >= 0 else None
                cursor = start if span is None or span[0] > start else max(start, min(span[1] + step, end - need * step))
                while cursor < end:
                    batch = self.source.fetch_candles(market, timeframe, cursor, self.source.max_limit)
                    batch = [c for c in batch if cursor <= c.ts < end]
                    if not batch:
                        break
                    self.store.upsert(self.source.name, market, timeframe, batch)
                    cursor = batch[-1].ts + step
                # Aufwaermen auf denselben Kerzen wie der Backtest: Pausen ohne Handel flach aufgefuellt. Das gilt auch
                # fuer eine Pause, die beim Neustart noch laeuft: die Strategie hat diese flachen Kerzen vor dem Neustart
                # gesehen und muss sie wieder sehen.
                history[market], _ = fill_small_gaps(self.store.load(self.source.name, market, timeframe, start, end),
                                                     timeframe, allowed_gap_bars(timeframe, self.max_no_trade_hours),
                                                     # Erster Start ueberhaupt: nichts ist verarbeitet, eine fehlende
                                                     # juengste Kerze kann noch unterwegs sein und wird nicht aufgefuellt
                                                     until=first if done >= 0 else None, partial=True)
            newest = end - step
            late = [m for m, cs in history.items() if not cs or cs[-1].ts < newest]
            if done < 0 and late and self._now_ms() - end < self.no_trade_grace * 1000:
                # Erster Start kurz nach Kerzenschluss, und die juengste Kerze eines Marktes ist noch unterwegs: diese
                # Kerze gehoert nicht zum Aufwaermen. Der erste Durchlauf holt und verarbeitet sie fuer alle Maerkte.
                first = newest
            self.engine.warm_up(timeframe, {m: [c for c in cs if c.ts < first] for m, cs in history.items()}, since)
        self.engine.osm.start(quotes={self.engine.quote})                 # Unbekanntes klaeren, offene Orders nachsehen (nach jedem Neustart)
        diffs = self.engine.reconcile()
        self._last_reconcile = self._clock()
        self.engine.mark_start()
        self.started = True
        state = "ANGEHALTEN wegen Abweichung im Abgleich" if diffs else "bereit"
        self.notifier.send("info", f"Bot gestartet ({self.engine.mode}), {len(self.engine.slots)} Strategien, {state}.")

    def _lock(self) -> None:
        process_lock(self.engine.conn, self.engine.account_id, self.engine.mode)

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
        for job in self.background:
            try:
                job()
            except Exception as exc:
                if self.engine.conn.lost:
                    raise
                audit(self.engine.conn, "background_error", {"error": repr(exc)})
        heartbeat.beat(self.engine.conn, clock=self._clock, ping=self._ping)
        return processed

    def _enforce_kill(self) -> None:
        """Ein Stopp-Kennzeichen "flatten" (Knopf, CLI, Risk Manager) wird im naechsten Durchlauf umgesetzt, solange noch
        Positionen offen sind, nicht erst zur naechsten Kerze."""
        if self.engine.osm.flags.level() != "flatten" or not self.engine._positions():
            return
        status = self.engine.flatten("Stopp-Kennzeichen Glattstellen", actor="risk")
        self.notifier.send("stopp", f"Notabschaltung: Glattstellung {status}.")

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
            waiting = self.engine.has_pending_market_orders(timeframe)
            fresh = self.prices.fetch_prices(markets) if by_ts or waiting else {}
        except Exception as exc:        # Datenquelle weg: nicht handeln, einmal melden, weiter versuchen
            if self.engine.conn.lost:   # das ist die Datenbank, nicht die Datenquelle: nach oben, mit Alarm
                raise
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
        self._fill_no_trade(timeframe, markets, by_ts, since, step, now)
        timeline = sorted(by_ts)
        # Jede faellige Kerze wird geprueft, auch eine, die fuer alle Maerkte fehlt
        last_due = (now // step) * step - step
        due = range(since, last_due + 1, step) if since >= 0 and last_due - since <= 500 * step else timeline
        for ts in due:
            have = set(by_ts.get(ts, {}))
            # Eine eben erst geschlossene Kerze darf noch unterwegs sein: gemeldet wird sie erst, wenn schon
            # eine spaetere da ist oder eine ganze Kerzenlaenge vergangen ist.
            if not have and ts + 2 * step > now and not any(t > ts for t in timeline):
                continue
            self._report_gaps(timeframe, ts, set(markets) - have, have)
        # Wartet noch eine Market-Order (z. B. Absturz zwischen Kerzenschluss und Ausfuehrung), wird sie zuerst
        # ausgefuehrt: zur Eroeffnung der Folgekerze, falls die schon vorliegt, sonst zum aktuellen Kurs.
        if waiting:
            if timeline and timeline[0] == since:
                self.engine.on_open(timeframe, since, {m: c.open for m, c in by_ts[since].items()})
            elif not timeline:
                self.engine.on_open(timeframe, max(since, (now // step) * step), fresh)
        for i, ts in enumerate(timeline):
            self.engine.on_close(timeframe, ts, by_ts[ts], now=now if i == len(timeline) - 1 else max(now, ts + step))
            # Naechster Kurs: beim Nachholen die Eroeffnung der Folgekerze, sonst der aktuelle Kurs der Boerse
            if i + 1 < len(timeline):
                opens = {m: c.open for m, c in by_ts[timeline[i + 1]].items()}
                self.engine.on_open(timeframe, timeline[i + 1], opens)
            else:
                self.engine.on_open(timeframe, ts + step, fresh)
        return len(timeline)

    def _fill_no_trade(self, timeframe: str, markets: list[str], by_ts: dict[int, dict[str, Candle]], since: int,
                       step: int, now: int) -> None:
        """Ergaenzt fehlende Kerzen als "kein Handel" (Bauplan J), damit Strategien dieselben Kerzen sehen wie im Backtest.

        Eine fehlende Kerze gilt nur dann als "kein Handel", wenn die Quelle nachweislich liefert: fuer denselben
        Zeitpunkt gibt es die Kerze eines anderen Marktes, oder es gibt schon eine spaetere Kerze. Fehlt alles,
        ist das ein Ausfall und bleibt eine Datenluecke. Ebenso, wenn die Pause laenger dauert als erlaubt.
        Die flache Kerze wird nicht gespeichert: in der Kerzentabelle steht nur, was die Boerse geliefert hat.
        """
        real = sorted(by_ts)
        if not real or since < 0:
            return
        newest = real[-1]
        # Die juengste Kerze eines Marktes darf noch kurz unterwegs sein: dann wird dieser Zeitpunkt erst im
        # naechsten Durchlauf verarbeitet, statt vorschnell "kein Handel" anzunehmen.
        if set(markets) - set(by_ts[newest]) and now - (newest + step) < self.no_trade_grace * 1000:
            del by_ts[newest]
            real = real[:-1]
            if not real:
                return
            newest = real[-1]
        limit = allowed_gap_bars(timeframe, self.max_no_trade_hours)
        last: dict[str, tuple[int, Decimal]] = {}
        for market in markets:
            row = self.engine.conn.execute(
                "SELECT ts, close FROM candles WHERE exchange = ? AND market = ? AND timeframe = ? AND ts < ?"
                " ORDER BY ts DESC LIMIT 1", (self.source.name, market, timeframe, since)).fetchone()
            if row is not None:
                last[market] = (int(row[0]), row[1])
        for ts in range(since, newest + 1, step):
            bars = by_ts.setdefault(ts, {})
            for market in markets:
                if market in bars:
                    last[market] = (ts, bars[market].close)      # echte Kerze der Boerse
                    continue
                known = last.get(market)
                if known is None or (ts - known[0]) // step > limit:
                    continue                    # kein Vorgaenger oder Pause zu lang: Datenluecke, wird gemeldet
                px = known[1]
                bars[market] = Candle(ts, px, px, px, px, 0)
                audit(self.engine.conn, "no_trade_candle", {"timeframe": timeframe, "market": market, "candle": iso(ts)},
                      account_id=self.engine.account_id, ts=ts)
            if not bars:
                del by_ts[ts]

    def _report_gaps(self, timeframe: str, ts: int, missing: set[str], present: set[str]) -> None:
        """Fehlt die Kerze eines Marktes, wird das protokolliert und einmal gemeldet, nie still uebergangen.

        Kurze Pausen ohne Handel sind keine Luecke (siehe ``_fill_no_trade``). Gemeldet wird, was darueber hinausgeht.
        Fuer diesen Markt gibt es in der Kerze kein Signal und keine Ausfuehrung; sein Stop an der Boerse bleibt.
        """
        for market in sorted(missing):
            audit(self.engine.conn, "data_gap", {"timeframe": timeframe, "market": market, "candle": iso(ts)},
                  account_id=self.engine.account_id, ts=ts)
            if (timeframe, market) not in self._gaps:
                self._gaps.add((timeframe, market))
                self.notifier.send("fehler", f"Datenluecke: keine Kerze fuer {market} ({timeframe}, {iso(ts)} UTC).")
        for market in sorted(present):
            if (timeframe, market) in self._gaps:
                self._gaps.discard((timeframe, market))
                self.notifier.send("info", f"Datenluecke beendet: {market} ({timeframe}) liefert wieder Kerzen.")

    def _commands(self) -> None:
        for command in self.notifier.poll_commands():
            if command == "/stop":
                status = self.engine.flatten("Telegram-Befehl /stop", actor="admin (telegram)")
                self.notifier.send("stopp", f"Notabschaltung ausgefuehrt (Glattstellung {status}), Bot gestoppt.")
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
                if self.engine.conn.lost:
                    # Ohne Datenbank gibt es keinen sicheren Zustand: melden (ohne Datenbank) und beenden.
                    # Die Stops liegen an der Boerse. Den Neustart uebernimmt Docker (--restart unless-stopped,
                    # siehe docs/DEPLOY.md). Ein gewoehnlicher Abfragefehler landet hier nicht.
                    self.notifier.send_direct("fehler", f"Datenbank nicht erreichbar, Bot beendet sich: {exc!r}")
                    raise
                audit(self.engine.conn, "runner_error", {"error": repr(exc)})
                self.notifier.send("fehler", f"Fehler im Durchlauf: {exc!r}")
            self._sleep(interval)
